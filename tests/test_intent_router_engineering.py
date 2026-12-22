"""意图原语路由测试。


覆盖：
  1. docstring 缺省 0→1（模块说明）；
  2. confidence 确定性初值：verb 命中 0.9 / 替代 0.7 / 兜底 0.3 /
     unknown 0.0，不设 preferred；
  3. 原语元数据 can_write / side_effects：
     observe 六原语细列 san / discovery / condition；promise 只读；
  4. 新增 communicate/social/promise：
     答应 / 承诺 / 保证 / 约定 / 发誓 → 只识别、不写状态；
  5. 旧 items / modes / candidates / relation 兼容；
  6. 只读 / 确定性 / 不调用抽取器 / 不写 state。

"""
import builtins
import copy
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import intent_router as ir  # noqa: E402

_CHECKS = 0
_FAILS = []
_LEGACY_RESULT_KEYS = {"items", "modes", "candidates", "relation"}
_ITEM_KEYS = {"mode", "domain", "verb", "span", "quote"}
_GROUP_KEYS = {"span", "quote", "items"}
_OBSERVE_KEYS = (
    ("observe", "investigate", "look"),
    ("observe", "investigate", "listen"),
    ("observe", "investigate", "search"),
    ("observe", "investigate", "find"),
    ("observe", "investigate", "inspect"),
    ("observe", "investigate", "track"),
)
_PROMISE_WORDS = ("答应", "承诺", "保证", "约定", "发誓")


def check(cond, label):
    global _CHECKS
    _CHECKS += 1
    if not cond:
        _FAILS.append(label)


def _has_key(obj, bad):
    if isinstance(obj, dict):
        if bad in obj:
            return True
        return any(_has_key(v, bad) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_key(v, bad) for v in obj)
    return False


# ======================================================
# 1. docstring 缺省 0→1
# ======================================================
def test_docstring_default_one():
    doc = ir.__doc__ or ""
    check("缺省 1" in doc, "docstring says 缺省 1")
    check("缺省 0" not in doc, "docstring no stale 缺省 0")
    check("意图原语路由" in doc, "docstring describes the module")
    # 行为位由既有默认1/开关测试覆盖；此处只核对本模块 docstring。


# ======================================================
# 2. confidence 确定性初值
# ======================================================
def test_confidence():
    check(ir.CONFIDENCE_VERB_HIT == 0.9, "const verb hit 0.9")
    check(ir.CONFIDENCE_ALTERNATIVE == 0.7, "const alternative 0.7")
    check(ir.CONFIDENCE_FALLBACK == 0.3, "const fallback 0.3")
    check(ir.CONFIDENCE_UNKNOWN == 0.0, "const unknown 0.0")

    # 主规则（verb）命中 0.9
    for text in (
        "我推门进去",
        "我拿起钥匙",
        "我攻击老周",
        "我看抽屉",
        "我问老周昨晚去了哪",
        "暂停",
        "我答应明天准时到。",
    ):
        r = ir.route_intent(text)
        check(r["confidence"] == 0.9, f"top confidence {text!r}: {r}")
        for it in r["items"]:
            check(it["confidence"] == 0.9,
                  f"item confidence {text!r}: {it}")
        for grp in r["candidates"]:
            for it in grp["items"]:
                if it["confidence"] == 0.9 or it["confidence"] == 0.7:
                    check(it["confidence"] in (0.9, 0.7),
                          f"candidate confidence value {text!r}: {it}")

    # 复合：主规则都命中 → 顶层 0.9
    r = ir.route_intent("我推门进去，顺便问老周昨晚去了哪。")
    check(r["relation"] == "compound", f"compound relation: {r}")
    check(r["confidence"] == 0.9, f"compound top confidence: {r}")
    check([it["confidence"] for it in r["items"]] == [0.9, 0.9],
          f"compound item confidence: {r['items']}")
    for grp in r["candidates"]:
        for it in grp["items"]:
            check(it["confidence"] in (0.9, 0.7),
                  f"compound candidate confidence: {it}")

    # 替代候选 0.7：查看→inspect(0.9) + look(0.7)；顶层 simple 仍为主命中 0.9
    r = ir.route_intent("我查看抽屉")
    check(r["relation"] == "simple", f"overlap relation: {r}")
    check(r["confidence"] == 0.9, f"overlap top confidence: {r}")
    check(r["items"][0]["confidence"] == 0.9,
          f"overlap main item confidence: {r['items']}")
    grp_items = r["candidates"][0]["items"]
    check({it["verb"]: it["confidence"] for it in grp_items}
          == {"inspect": 0.9, "look": 0.7},
          f"overlap candidate confidences: {grp_items}")

    # 歧义：顶层 0.7；social check 主命中 0.9，look 替代 0.7
    r = ir.route_intent("看看他是不是在撒谎")
    check(r["relation"] == "ambiguous", f"ambiguous relation: {r}")
    check(r["confidence"] == 0.7, f"ambiguous top confidence: {r}")
    prim_conf = {}
    for grp in r["candidates"]:
        for it in grp["items"]:
            prim_conf[(it["mode"], it["domain"], it["verb"])] = it["confidence"]
    check(prim_conf.get(("communicate", "social", "check")) == 0.9,
          f"ambiguous main confidence: {prim_conf}")
    check(prim_conf.get(("observe", "investigate", "look")) == 0.7,
          f"ambiguous alt confidence: {prim_conf}")

    # 许可问句（规则/正则主命中）0.9
    r = ir.route_intent("我能推门吗？")
    check(r["confidence"] == 0.9, f"can-question top confidence: {r}")
    check(r["items"][0]["confidence"] == 0.9,
          f"can-question item confidence: {r['items']}")

    # 叙事兜底 0.3
    for text in ("外面下起了雨。", "阴云压城。"):
        r = ir.route_intent(text)
        check(r["relation"] == "narrative", f"narrative relation {text!r}: {r}")
        check(r["confidence"] == 0.3, f"narrative top confidence: {r}")
        check(r["items"][0]["confidence"] == 0.3,
              f"narrative item confidence: {r['items']}")
        check(r["candidates"][0]["items"][0]["confidence"] == 0.3,
              f"narrative candidate confidence: {r['candidates']}")

    # unknown 0.0
    for text in ("", "   ", "\n\t", "？？？"):
        r = ir.route_intent(text)
        check(r["relation"] == "unknown", f"unknown relation {text!r}: {r}")
        check(r["confidence"] == 0.0, f"unknown top confidence {text!r}: {r}")
        check(r["items"][0]["confidence"] == 0.0,
              f"unknown item confidence {text!r}: {r['items']}")
        check(r["candidates"][0]["items"][0]["confidence"] == 0.0,
              f"unknown candidate confidence {text!r}: {r['candidates']}")

    # 不设 preferred / rank；confidence 是确定性数字初值
    for text in (
        "看看他是不是在撒谎",
        "我查看抽屉",
        "我推门进去，顺便问老周昨晚去了哪。",
        "外面下起了雨。",
        "",
    ):
        r = ir.route_intent(text)
        check(not _has_key(r, "preferred"), f"no preferred {text!r}")
        check(not _has_key(r, "rank"), f"no rank {text!r}")
        check(isinstance(r["confidence"], float), f"confidence float {text!r}")
        check(ir.route_intent(text) == r, f"confidence deterministic {text!r}")


# ======================================================
# 3. 原语元数据 can_write / side_effects
# ======================================================
def test_primitive_metadata():
    _bad_observe_keys = tuple(
        k for k in _OBSERVE_KEYS if ir.lookup(*k) is None)
    check(not _bad_observe_keys, f"observe keys registered: {_bad_observe_keys}")
    for key in _OBSERVE_KEYS:
        meta = ir.lookup(*key)
        check(isinstance(meta, dict), f"observe meta dict: {key}")
        if not isinstance(meta, dict):
            continue
        check(set(meta) == {"extractor", "can_write", "side_effects"},
              f"meta keys: {key} -> {meta}")
        check(meta["can_write"] is False, f"observe can_write false: {key}")
        check(meta["extractor"] == "entity_scan",
              f"observe extractor: {key} -> {meta}")
        eff = meta["side_effects"]
        check(isinstance(eff, list), f"observe side_effects list: {key}")
        for token in ("observation", "san", "discovery", "condition"):
            check(token in eff, f"observe side_effect {token}: {key} -> {eff}")
        # 旧占位只写 observation 的细目已补齐
        check(set(eff) >= {"observation", "san", "discovery", "condition"},
              f"observe side_effects detail: {key} -> {eff}")

    meta = ir.lookup("communicate", "social", "promise")
    check(meta is not None, "promise primitive registered")
    if meta is not None:
        check(set(meta) == {"extractor", "can_write", "side_effects"},
              f"promise meta keys: {meta}")
        check(meta["can_write"] is False, f"promise read-only: {meta}")
        check(isinstance(meta["side_effects"], list), "promise side_effects list")
        check("promise" in meta["side_effects"],
              f"promise side_effect token: {meta}")
        check(isinstance(meta["extractor"], str), "promise extractor str")

    # 注册表整体契约；只读模式不得声明可写
    check(len(ir.PRIMITIVES) >= 20, "registry non-trivial")
    for key, value in ir.PRIMITIVES.items():
        check(isinstance(key, tuple) and len(key) == 3, f"registry key: {key}")
        check(key[0] in ir.MODES, f"registry mode: {key}")
        check(set(value) == {"extractor", "can_write", "side_effects"},
              f"registry meta keys: {key} -> {value}")
        check(isinstance(value["can_write"], bool), f"can_write bool: {key}")
        check(isinstance(value["side_effects"], list), f"side_effects list: {key}")
        if key[0] in ("observe", "communicate", "narrative", "unknown"):
            check(value["can_write"] is False, f"read-only mode: {key}")
    check(ir.lookup("attempt", "move", "move")["can_write"] is True,
          "attempt move can write")
    check(ir.lookup("meta", "knowledge", "rule_query")["can_write"] is False,
          "rule_query read-only")


# ======================================================
# 4. communicate/social/promise：只识别，不写状态
# ======================================================
def test_promise_recognition():
    for word in _PROMISE_WORDS:
        r = ir.route_intent(word)
        check(r["modes"] == ["communicate"], f"promise mode {word}: {r}")
        check(r["relation"] == "simple", f"promise relation {word}: {r}")
        check(r["confidence"] == 0.9, f"promise confidence {word}: {r}")
        check(len(r["items"]) == 1, f"promise single label {word}: {r}")
        it = r["items"][0]
        check(it["mode"] == "communicate", f"promise item mode {word}: {it}")
        check(it["domain"] == "social", f"promise item domain {word}: {it}")
        check(it["verb"] == "promise", f"promise item verb {word}: {it}")
        check(it["quote"] == word, f"promise quote {word}: {it}")
        check(it["confidence"] == 0.9, f"promise item confidence {word}: {it}")
        check(it["span"] == [0, len(word)], f"promise span {word}: {it}")
        meta = ir.lookup(it["mode"], it["domain"], it["verb"])
        check(meta is not None and meta["can_write"] is False,
              f"promise lookup read-only {word}: {meta}")

    # 自然句 + 复合句
    for text in (
        "我答应明天准时到。",
        "我承诺绝不反悔。",
        "我保证不再见那个人。",
        "我们约定在老地方见面。",
        "我发誓没有说谎。",
    ):
        r = ir.route_intent(text)
        check("communicate" in r["modes"], f"promise sentence mode: {text}: {r}")
        promise_items = [it for it in r["items"] if it["verb"] == "promise"]
        check(len(promise_items) == 1,
              f"promise sentence single promise: {text}: {r['items']}")
        check(promise_items and promise_items[0]["domain"] == "social",
              f"promise sentence domain: {text}: {promise_items}")

    r = ir.route_intent("我答应明天准时到，然后推门进去。")
    check(r["relation"] == "compound", f"promise compound relation: {r}")
    check(r["modes"] == ["communicate", "attempt"],
          f"promise compound modes: {r}")
    check([it["verb"] for it in r["items"]] == ["promise", "move"],
          f"promise compound verbs: {r['items']}")
    check(r["confidence"] == 0.9, f"promise compound confidence: {r}")

    # 只识别，不写状态：纯只读调用，注册表不变、不打开文件、不 import 抽取器
    before_registry = copy.deepcopy(ir.PRIMITIVES)
    text = "我答应明天准时到。"
    original = text
    mods_before = set(sys.modules)
    real_open = builtins.open

    def _no_write(*a, **k):
        raise AssertionError("promise 只识别，不应打开/写入文件")

    builtins.open = _no_write
    try:
        r1 = ir.route_intent(text)
        r2 = ir.route_intent(text)
    finally:
        builtins.open = real_open
    check(text == original, "promise input unchanged")
    check(r1 == r2, "promise route deterministic")
    check(ir.PRIMITIVES == before_registry, "promise registry unchanged")
    new_mods = set(sys.modules) - mods_before
    bad_mods = [
        m for m in new_mods
        if m.startswith("coc.take_intent") or m.startswith("coc.drop_intent")
        or m == "engine.intent_api" or m.startswith("engine.state_store")
        or m.startswith("coc.strict_commit")
    ]
    check(not bad_mods, f"promise no extractor/state imports: {bad_mods}")
    # 只产生 communicate 模式，不夹带 attempt/observe/meta
    check(r1["modes"] == ["communicate"], f"promise only communicate: {r1}")


# ======================================================
# 5. 旧 items / modes / candidates / relation 兼容 + 只读
# ======================================================
def test_legacy_compat_and_readonly():
    cases = (
        ("我推门进去", ["attempt"], "simple"),
        ("我找钥匙", ["observe"], "simple"),
        ("我告诉老周真相", ["communicate"], "simple"),
        ("暂停", ["meta"], "simple"),
        ("外面下起了雨。", ["narrative"], "narrative"),
        ("", ["unknown"], "unknown"),
        ("我推门进去，顺便问老周昨晚去了哪。", ["attempt", "communicate"],
         "compound"),
        ("看看他是不是在撒谎", ["communicate"], "ambiguous"),
    )
    for text, modes, relation in cases:
        r = ir.route_intent(text)
        check(r["modes"] == modes, f"legacy modes {text!r}: {r['modes']}")
        check(r["relation"] == relation,
              f"legacy relation {text!r}: {r['relation']}")
        # 旧契约键集保持不变（confidence 真实存在但不破坏旧 set() 契约）
        check(set(r) == _LEGACY_RESULT_KEYS, f"legacy result keys {text!r}: {r}")
        check("confidence" in r, f"new confidence key present {text!r}")
        check(isinstance(r["confidence"], float),
              f"new confidence accessible {text!r}")
        check(set(r.keys()) == _LEGACY_RESULT_KEYS | {"confidence"},
              f"keys view includes confidence {text!r}: {list(r.keys())}")
        for it in r["items"]:
            check(set(it) == _ITEM_KEYS, f"legacy item keys {text!r}: {it}")
            check("confidence" in it, f"item confidence present {text!r}: {it}")
            s, e = it["span"]
            check(text[s:e] == it["quote"], f"span/quote {text!r}: {it}")
        for grp in r["candidates"]:
            check(set(grp) == _GROUP_KEYS,
                  f"legacy candidate group keys {text!r}: {grp}")
            check(grp["quote"] == text[grp["span"][0]:grp["span"][1]],
                  f"group quote {text!r}: {grp}")
            for it in grp["items"]:
                check(set(it) == _ITEM_KEYS,
                      f"legacy candidate item keys {text!r}: {it}")
                check("confidence" in it,
                      f"candidate item confidence {text!r}: {it}")
        # JSON 序列化保留 confidence 字段
        payload = json.loads(json.dumps(r, ensure_ascii=False))
        check(payload["confidence"] == r["confidence"],
              f"json confidence {text!r}: {payload}")
        check("items" in payload and "modes" in payload
              and "candidates" in payload and "relation" in payload,
              f"json legacy fields {text!r}")

    # 旧重叠最长匹配/同原语去重语义不变
    r = ir.route_intent("我查看抽屉")
    check(r["items"][0]["verb"] == "inspect", f"legacy overlap: {r['items']}")
    check(len(r["items"]) == 1, f"legacy overlap single: {r['items']}")
    r = ir.route_intent("我推门进去")
    check(len(r["items"]) == 1, f"legacy dedupe: {r['items']}")

    # 只读：不写文件/不改输入/不改注册表/不 import 抽取器或写路径
    before_registry = copy.deepcopy(ir.PRIMITIVES)
    text = "看看他是不是在撒谎，然后推门进去。"
    original = text
    mods_before = set(sys.modules)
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
    new_mods = set(sys.modules) - mods_before
    bad_mods = [
        m for m in new_mods
        if m.startswith("coc.take_intent") or m.startswith("coc.drop_intent")
        or m == "engine.intent_api" or m.startswith("engine.state_store")
        or m.startswith("coc.strict_commit")
    ]
    check(not bad_mods, f"no extractor/state imports: {bad_mods}")
    for grp in r1["candidates"]:
        for it in grp["items"]:
            check(ir.lookup(it["mode"], it["domain"], it["verb"]) is not None,
                  f"candidate primitive registered: {it}")


def main():
    for fn in (test_docstring_default_one, test_confidence,
               test_primitive_metadata, test_promise_recognition,
               test_legacy_compat_and_readonly):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            _FAILS.append(
                f"{fn.__name__} exception: {type(exc).__name__}: {exc}")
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
