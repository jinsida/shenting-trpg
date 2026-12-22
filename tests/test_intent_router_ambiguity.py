"""意图路由复合/歧义候选测试。


覆盖：
  1. compound：不同 span 按语序成组；
  2. ambiguous：同 span/重叠替代保留（含「看看他是不是在撒谎」→ observe + social check）；
  3. 候选不丢（重叠的短匹配保留在 candidates，legacy items 仍按最长匹配）；
  4. simple / narrative / unknown；
  5. 现有 items/modes 兼容（含本文件不复制旧用例，仅核对结构与语义）；
  6. 不设 preferred、只读、确定性；
  7. 新原语 communicate/social/check 已登记且声明只读。

运行：python -X utf8 -B tests/test_intent_router_ambiguity.py
"""
import builtins
import copy
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import intent_router as ir  # noqa: E402

_CHECKS = 0
_FAILS = []
_RESULT_KEYS = {"items", "modes", "candidates", "relation"}
_ITEM_KEYS = {"mode", "domain", "verb", "span", "quote"}
_GROUP_KEYS = {"span", "quote", "items"}
_RELATIONS = {"simple", "compound", "ambiguous", "narrative", "unknown"}


def check(cond, label):
    global _CHECKS
    _CHECKS += 1
    if not cond:
        _FAILS.append(label)


def _check_item_shape(text, it, label):
    check(set(it) == _ITEM_KEYS, f"{label} item keys: {it}")
    s, e = it["span"]
    check(isinstance(it["span"], list) and len(it["span"]) == 2,
          f"{label} span shape: {it}")
    check(isinstance(s, int) and isinstance(e, int) and 0 <= s <= e <= len(text),
          f"{label} span bounds: {it}")
    check(isinstance(it["quote"], str), f"{label} quote type: {it}")
    check(text[s:e] == it["quote"], f"{label} span/quote: {it}")
    check(ir.lookup(it["mode"], it["domain"], it["verb"]) is not None,
          f"{label} registry lookup: {it}")


def _check_result_shape(text, r, label):
    check(set(r) == _RESULT_KEYS, f"{label} result keys: {r}")
    check(isinstance(r["items"], list), f"{label} items list")
    check(isinstance(r["modes"], list), f"{label} modes list")
    check(isinstance(r["candidates"], list), f"{label} candidates list")
    check(r["relation"] in _RELATIONS, f"{label} relation value: {r['relation']}")
    for it in r["items"]:
        _check_item_shape(text, it, f"{label} items")
    for grp in r["candidates"]:
        check(set(grp) == _GROUP_KEYS, f"{label} group keys: {grp}")
        gs, ge = grp["span"]
        check(isinstance(grp["span"], list) and len(grp["span"]) == 2,
              f"{label} group span shape: {grp}")
        check(0 <= gs <= ge <= len(text), f"{label} group span bounds: {grp}")
        check(grp["quote"] == text[gs:ge], f"{label} group quote: {grp}")
        check(isinstance(grp["items"], list) and grp["items"],
              f"{label} group items non-empty: {grp}")
        for it in grp["items"]:
            _check_item_shape(text, it, f"{label} candidate")
    # legacy modes 由 items 按首次出现顺序去重而来
    expect_modes = []
    for it in r["items"]:
        if it["mode"] not in expect_modes:
            expect_modes.append(it["mode"])
    check(r["modes"] == expect_modes, f"{label} modes derived from items: {r}")
    # 候选组按语序
    starts = [grp["span"][0] for grp in r["candidates"]]
    check(starts == sorted(starts), f"{label} candidate span order: {starts}")


def _all_candidate_prims(r):
    out = []
    for grp in r["candidates"]:
        for it in grp["items"]:
            key = (it["mode"], it["domain"], it["verb"])
            if key not in out:
                out.append(key)
    return out


# ======================================================
# 1. compound：不同 span 按语序成组
# ======================================================
def test_compound():
    text = "我推门进去，顺便问老周昨晚去了哪。"
    r = ir.route_intent(text)
    _check_result_shape(text, r, "compound")
    check(r["relation"] == "compound", f"compound relation: {r['relation']}")
    check(r["modes"] == ["attempt", "communicate"], f"compound modes: {r}")
    check([it["mode"] for it in r["items"]] == ["attempt", "communicate"],
          f"compound items order: {r['items']}")
    check([it["verb"] for it in r["items"]] == ["move", "ask"],
          f"compound item verbs: {r['items']}")
    check(len(r["candidates"]) == 2, f"compound candidate groups: {r['candidates']}")
    group_starts = [g["span"][0] for g in r["candidates"]]
    check(group_starts == sorted(group_starts), f"compound group order: {group_starts}")
    check(group_starts[0] < group_starts[1], f"compound distinct spans: {group_starts}")
    check(_all_candidate_prims(r) == [
        ("attempt", "move", "move"),
        ("communicate", "social", "ask"),
    ], f"compound candidate prims: {_all_candidate_prims(r)}")

    text = "我先看抽屉，然后告诉老周，最后保存进度。"
    r = ir.route_intent(text)
    _check_result_shape(text, r, "triple")
    check(r["relation"] == "compound", f"triple relation: {r['relation']}")
    check([it["verb"] for it in r["items"]] == ["look", "tell", "save"],
          f"triple verbs: {r['items']}")
    check(len(r["candidates"]) == 3, f"triple groups: {r['candidates']}")
    starts = [it["span"][0] for it in r["items"]]
    check(starts == sorted(starts), f"triple word order: {starts}")

    text = "告诉我答案，我先找钥匙。"
    r = ir.route_intent(text)
    _check_result_shape(text, r, "reverse-compound")
    check(r["relation"] == "compound", f"reverse relation: {r['relation']}")
    check([it["verb"] for it in r["items"]] == ["tell", "find"],
          f"reverse verbs: {r['items']}")


# ======================================================
# 2. ambiguous：同 span/重叠替代保留；典型例
# ======================================================
def test_ambiguous():
    # 典型：「看看他是不是在撒谎」→ observe + social check 两候选
    text = "看看他是不是在撒谎"
    r = ir.route_intent(text)
    _check_result_shape(text, r, "ambiguous-example")
    check(r["relation"] == "ambiguous", f"example relation: {r['relation']}")
    prims = _all_candidate_prims(r)
    check(("observe", "investigate", "look") in prims,
          f"example observe candidate: {prims}")
    check(("communicate", "social", "check") in prims,
          f"example social check candidate: {prims}")
    check(len(prims) == 2, f"example exactly two route prims: {prims}")
    # 两个候选必须在同一组（同 span/重叠替代）
    groups_with_both = [
        g for g in r["candidates"]
        if {("observe", "investigate", "look"),
            ("communicate", "social", "check")}
        <= {(it["mode"], it["domain"], it["verb"]) for it in g["items"]}
    ]
    check(len(groups_with_both) == 1,
          f"example both candidates in one group: {r['candidates']}")
    # social check 原语登记为只读
    meta = ir.lookup("communicate", "social", "check")
    check(meta is not None, "social check registry exists")
    check(meta is not None and meta["can_write"] is False,
          f"social check readonly: {meta}")

    # 无观察词时仍识别 social check，但不构成歧义
    text = "他是不是在撒谎"
    r = ir.route_intent(text)
    _check_result_shape(text, r, "social-check-only")
    check(r["relation"] == "simple", f"social check only relation: {r['relation']}")
    check(_all_candidate_prims(r) == [("communicate", "social", "check")],
          f"social check only prims: {_all_candidate_prims(r)}")


# ======================================================
# 3. 候选不丢：重叠短匹配保留在 candidates
# ======================================================
def test_candidates_not_dropped():
    # 「查看」与内含「看」：legacy items 只留 inspect，但候选不丢 look
    text = "我查看抽屉"
    r = ir.route_intent(text)
    _check_result_shape(text, r, "overlap-kept")
    check(len(r["items"]) == 1 and r["items"][0]["verb"] == "inspect",
          f"legacy longest keeps inspect: {r['items']}")
    prims = _all_candidate_prims(r)
    check(("observe", "investigate", "inspect") in prims,
          f"inspect candidate present: {prims}")
    check(("observe", "investigate", "look") in prims,
          f"short look candidate not dropped: {prims}")
    check(len(prims) == 2, f"overlap alternatives count: {prims}")
    check(r["relation"] == "simple", f"same-mode alternative relation: {r['relation']}")

    # 「查看了」同理保留「看」候选（不同起点、重叠）
    text = "我查看了他的抽屉"
    r = ir.route_intent(text)
    _check_result_shape(text, r, "overlap-kept-2")
    prims = _all_candidate_prims(r)
    check(("observe", "investigate", "inspect") in prims,
          f"inspect-2 candidate present: {prims}")
    check(("observe", "investigate", "look") in prims,
          f"look-2 candidate present: {prims}")
    check(r["items"][0]["verb"] == "inspect",
          f"legacy longest keeps inspect-2: {r['items']}")

    # 同原语跨 span（「看看」两次看）合并为一条候选，不重复堆叠
    text = "看看他是不是在撒谎"
    r = ir.route_intent(text)
    looks = [
        it for g in r["candidates"] for it in g["items"]
        if it["verb"] == "look"
    ]
    check(len(looks) == 1, f"duplicate same-prim collapsed: {looks}")
    check(len(looks) == 1 and looks[0]["span"] == [0, 1],
          f"same-prim keeps earliest/longest: {looks}")


# ======================================================
# 4. simple / narrative / unknown
# ======================================================
def test_simple_narrative_unknown():
    text = "我推门进去"
    r = ir.route_intent(text)
    _check_result_shape(text, r, "simple")
    check(r["relation"] == "simple", f"simple relation: {r['relation']}")
    check(r["modes"] == ["attempt"], f"simple modes: {r}")
    check(len(r["items"]) == 1, f"simple item count: {r['items']}")
    check(len(r["candidates"]) == 1, f"simple candidate groups: {r['candidates']}")
    check(r["candidates"][0]["items"][0]["verb"] == "move",
          f"simple candidate verb: {r['candidates']}")

    # 许可问句保持 communicate/can 单标签
    text = "我能推门吗？"
    r = ir.route_intent(text)
    _check_result_shape(text, r, "can-simple")
    check(r["relation"] == "simple", f"can relation: {r['relation']}")
    check(r["modes"] == ["communicate"], f"can modes: {r}")
    check(len(r["items"]) == 1 and r["items"][0]["domain"] == "move"
          and r["items"][0]["verb"] == "can", f"can item: {r['items']}")

    # narrative
    text = "外面下起了雨。"
    r = ir.route_intent(text)
    _check_result_shape(text, r, "narrative")
    check(r["relation"] == "narrative", f"narrative relation: {r['relation']}")
    check(r["modes"] == ["narrative"], f"narrative modes: {r}")
    check(r["items"][0]["verb"] == "narrate", f"narrative verb: {r['items']}")
    check(r["candidates"][0]["items"][0]["mode"] == "narrative",
          f"narrative candidate: {r['candidates']}")

    # unknown（空白/无词）
    for text in ("", "   ", "\n\t", "？？？"):
        r = ir.route_intent(text)
        _check_result_shape(text, r, f"unknown {text!r}")
        check(r["relation"] == "unknown",
              f"unknown relation {text!r}: {r['relation']}")
        check(r["modes"] == ["unknown"],
              f"unknown modes {text!r}: {r}")
        check(r["items"][0]["span"] == [0, 0]
              and r["items"][0]["quote"] == "",
              f"unknown empty item {text!r}: {r['items']}")
        check(r["candidates"][0]["items"][0]["mode"] == "unknown",
              f"unknown candidate {text!r}: {r['candidates']}")


# ======================================================
# 5. 现有 items/modes 兼容
# ======================================================
def test_compat_items_modes():
    cases = (
        ("我推门进去", ["attempt"]),
        ("我拿起钥匙", ["attempt"]),
        ("我攻击老周", ["attempt"]),
        ("我被迫离开", ["attempt"]),
        ("我找钥匙", ["observe"]),
        ("我看抽屉", ["observe"]),
        ("我仔细听门外", ["observe"]),
        ("我搜书桌", ["observe"]),
        ("我问老周昨晚去了哪", ["communicate"]),
        ("我说别动", ["communicate"]),
        ("我告诉老周真相", ["communicate"]),
        ("暂停", ["meta"]),
        ("保存进度", ["meta"]),
        ("这个规则是什么", ["meta"]),
        ("重来", ["meta"]),
        ("外面下起了雨。", ["narrative"]),
        ("", ["unknown"]),
        ("我推门进去，顺便问老周昨晚去了哪。", ["attempt", "communicate"]),
        ("告诉我答案，我先找钥匙。", ["communicate", "observe"]),
        ("我先看抽屉，然后告诉老周，最后保存进度。",
         ["observe", "communicate", "meta"]),
    )
    for text, modes in cases:
        r = ir.route_intent(text)
        check(r["modes"] == modes, f"compat modes {text!r}: {r['modes']}")
        check("items" in r and "modes" in r, f"compat keys {text!r}")
        _check_result_shape(text, r, f"compat {text!r}")

    # legacy 重叠最长匹配语义不变
    r = ir.route_intent("我查看抽屉")
    check(r["modes"] == ["observe"] and len(r["items"]) == 1
          and r["items"][0]["verb"] == "inspect",
          f"compat overlap longest: {r}")
    # 同分句同原语去重语义不变
    r = ir.route_intent("我推门进去")
    check(len(r["items"]) == 1, f"compat dup prim dedupe: {r['items']}")
    # 物品/动作原语未受本次改动影响
    check(ir.lookup("attempt", "item", "take")["extractor"] == "take_intent",
          "take primitive unchanged")
    check(ir.lookup("observe", "investigate", "inspect")["can_write"] is False,
          "inspect primitive unchanged")


# ======================================================
# 6. 不设 preferred / 只读 / 确定性
# ======================================================
def _has_key(obj, bad):
    if isinstance(obj, dict):
        if bad in obj:
            return True
        return any(_has_key(v, bad) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_key(v, bad) for v in obj)
    return False


def test_no_preferred_and_readonly():
    texts = (
        "看看他是不是在撒谎",
        "我查看抽屉",
        "我推门进去，顺便问老周昨晚去了哪。",
        "我查看抽屉并检查他的抽屉",
        "他是不是在撒谎后我推门进去",
        "",
        "外面下起了雨。",
    )
    for text in texts:
        r = ir.route_intent(text)
        check(not _has_key(r, "preferred"), f"no preferred key {text!r}: {r}")
        check(not _has_key(r, "rank"), f"no rank key {text!r}: {r}")

    before_registry = copy.deepcopy(ir.PRIMITIVES)
    text = "看看他是不是在撒谎，然后推门进去。"
    original = text
    real_open = builtins.open

    def _no_write(*a, **k):
        raise AssertionError("intent_router 不应打开/写入文件")

    builtins.open = _no_write
    try:
        r1 = ir.route_intent(text)
        r2 = ir.route_intent(text)
    finally:
        builtins.open = real_open
    check(text == original, "input unchanged")
    check(r1 == r2, "route deterministic")
    check(ir.PRIMITIVES == before_registry, "registry unchanged")
    _check_result_shape(text, r1, "readonly-mixed")
    # 混合：观察/社交核对歧义组 + 移动组，relation 取歧义信号
    check(r1["relation"] == "ambiguous", f"mixed relation: {r1['relation']}")
    check(len(r1["candidates"]) == 2, f"mixed groups: {r1['candidates']}")
    # 所有候选原语都在只读注册表中
    for grp in r1["candidates"]:
        for it in grp["items"]:
            check(ir.lookup(it["mode"], it["domain"], it["verb"]) is not None,
                  f"candidate primitive registered: {it}")


def main():
    for fn in (test_compound, test_ambiguous, test_candidates_not_dropped,
               test_simple_narrative_unknown, test_compat_items_modes,
               test_no_preferred_and_readonly):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            _FAILS.append(f"{fn.__name__} exception: {type(exc).__name__}: {exc}")
    total = _CHECKS + len([f for f in _FAILS if f.endswith("exception")])
    if _FAILS:
        print(f"结果：{len(_FAILS)} 失败 / {total} 检查")
        for f in _FAILS:
            print("FAIL:", f)
        return 1
    print(f"结果：{_CHECKS}/{_CHECKS} 通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
