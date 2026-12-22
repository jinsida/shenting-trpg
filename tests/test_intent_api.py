# -*- coding: utf-8 -*-
"""A4.2 L1 输入意图解析测试（2026-12-12）。

覆盖约定 §一.2 / §二.1：
  1. OOC（``//`` 开头、前置空白、整条 ``//`` 边界）；
  2. 人物 / 物品 / 地点 / 线索 / 事件 / 自身 / unknown 查询；
  3. 动作（动词 + 目标、助词、标点截断、把字句、多条动作）；
  4. 元问题（规则 / 系统 / 提示词 / AI 身份）；
  5. 空输入 / 纯标点 / 歧义 / 非文本 → clarify；
  6. 固定优先级：OOC > meta > query > action > clarify；
  7. 同一输入重复一致；JSON 可序列化；返回对象互不共享；
  8. 无状态：模块全局不变、不 import coc / main / StateStore、纯标准库。

运行：``python -B tests/test_intent_api.py``
只依赖 engine.intent_api；不装配引擎、不联网、不写存档/日志、不碰端口。
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_MODULES_BEFORE_IMPORT = set(sys.modules)

import engine.intent_api as intent_api  # noqa: E402
from engine.intent_api import parse_intent  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
ENGINE_FILE = ROOT / "engine" / "intent_api.py"

_REQUIRED_KEYS = {"intent", "action", "query", "source_span", "confidence"}
_INTENTS = {"query", "action", "ooc", "meta", "clarify"}
_QUERY_KINDS = {"person", "item", "place", "event", "clue", "self", "unknown"}
_EXPECTED_CONFIDENCE = {
    "ooc": 1.0,
    "meta": 1.0,
    "query": 0.9,
    "action": 0.9,
    "clarify": 0.0,
}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _shape_ok(result) -> tuple[bool, str]:
    """输出骨架：键齐全、类型正确、枚举合法、span 合法。"""
    if not isinstance(result, dict):
        return False, f"not dict: {type(result).__name__}"
    if set(result) != _REQUIRED_KEYS:
        return False, f"keys={sorted(result)}"
    if result["intent"] not in _INTENTS:
        return False, f"intent={result['intent']!r}"
    action = result["action"]
    query = result["query"]
    if not isinstance(action, dict) or set(action) != {"verb", "target"}:
        return False, f"action={action!r}"
    if not isinstance(query, dict) or set(query) != {"kind", "ref"}:
        return False, f"query={query!r}"
    if not (isinstance(action["verb"], str) and isinstance(action["target"], str)):
        return False, f"action types={action!r}"
    if query["kind"] not in _QUERY_KINDS or not isinstance(query["ref"], str):
        return False, f"query types={query!r}"
    span = result["source_span"]
    if not (isinstance(span, list) and len(span) == 2
            and all(isinstance(x, int) and x >= 0 for x in span)
            and span[0] <= span[1]):
        return False, f"span={span!r}"
    confidence = result["confidence"]
    if not (isinstance(confidence, (int, float)) and 0.0 <= confidence <= 1.0):
        return False, f"confidence={confidence!r}"
    return True, ""


def assert_intent(
    name: str,
    text,
    intent: str,
    *,
    verb: str | None = None,
    target: str | None = None,
    kind: str | None = None,
    ref: str | None = None,
) -> None:
    """断言一条输入的分类结果、载荷、span、confidence。"""
    result = parse_intent(text)
    ok, why = _shape_ok(result)
    detail = why

    if ok and result["intent"] != intent:
        ok = False
        detail = f"intent={result['intent']!r} expected={intent!r}"

    if ok and intent == "action":
        expected_action = {"verb": verb or "", "target": target or ""}
        if result["action"] != expected_action:
            ok = False
            detail = f"action={result['action']!r} expected={expected_action!r}"
    elif ok and result["action"] != {"verb": "", "target": ""}:
        ok = False
        detail = f"non-action has action={result['action']!r}"

    if ok and intent == "query":
        expected_query = {"kind": kind or "unknown", "ref": ref or ""}
        if result["query"] != expected_query:
            ok = False
            detail = f"query={result['query']!r} expected={expected_query!r}"
    elif ok and result["query"] != {"kind": "unknown", "ref": ""}:
        ok = False
        detail = f"non-query has query={result['query']!r}"

    if ok:
        expected_confidence = _EXPECTED_CONFIDENCE[intent]
        if result["confidence"] != expected_confidence:
            ok = False
            detail = (f"confidence={result['confidence']!r} "
                      f"expected={expected_confidence!r}")

    if ok:
        span = result["source_span"]
        if intent == "clarify":
            expected_span = [0, 0]
        else:
            expected_span = [len(text) - len(text.lstrip()), len(text.rstrip())]
        if span != expected_span:
            ok = False
            detail = f"span={span!r} expected={expected_span!r}"
        elif intent != "clarify" and text[span[0]:span[1]] != text.strip():
            ok = False
            detail = f"span text={text[span[0]:span[1]]!r} != strip={text.strip()!r}"

    check(name, ok, detail)


# ============================================================
# 用例：OOC / meta / query / action / clarify
# ============================================================
def test_ooc() -> None:
    assert_intent("OOC·// 开头", "// 我出去一下", "ooc")
    assert_intent("OOC·前置空白 + 尾随空白", "  // 场外问一句  ", "ooc")
    assert_intent("OOC·交棒标记也是 OOC", "//骰子给你 侦查", "ooc")
    assert_intent("OOC·优先级高于 meta", "// 系统规则怎么走", "ooc")
    # 与 game_loop._is_ooc_input 同口径：单独 "//" 不是合法 OOC。
    assert_intent("OOC·单独 // 不是合法 OOC → clarify", "//", "clarify")
    assert_intent("OOC·// 加空白也不是合法 OOC → clarify", "//   ", "clarify")


def test_meta() -> None:
    assert_intent("meta·规则", "规则里怎么说", "meta")
    assert_intent("meta·系统", "这个系统怎么判定", "meta")
    assert_intent("meta·提示词", "提示词是什么", "meta")
    assert_intent("meta·你是不是AI", "你是不是AI", "meta")
    assert_intent("meta·大小写 AI", "你是ai吗", "meta")
    assert_intent("meta·优先级高于 query", "系统在哪", "meta")


def test_query() -> None:
    # 人物
    assert_intent("query·人物（谁）", "阿七是谁", "query", kind="person", ref="阿七")
    assert_intent("query·人物（谁在X）", "谁在门外", "query", kind="person", ref="门外")
    assert_intent("query·人物（X有谁）", "门外有谁", "query", kind="person", ref="门外")
    # 物品
    assert_intent("query·物品（带了什么）", "我带了什么", "query", kind="item", ref="我")
    assert_intent("query·物品（桌上有什么）", "桌上有什么", "query", kind="item", ref="桌上")
    assert_intent("query·物品（背包里有什么）", "背包里有什么", "query", kind="item", ref="背包里")
    # 地点
    assert_intent("query·地点（码头在哪）", "码头在哪", "query", kind="place", ref="码头")
    assert_intent("query·地点（仓库在哪里）", "仓库在哪里", "query", kind="place", ref="仓库")
    # 线索 / 事件 / 自身 / unknown
    assert_intent("query·线索（有什么线索）", "有什么线索", "query", kind="clue", ref="线索")
    assert_intent("query·线索（日志里写了什么）", "日志里写了什么", "query",
                  kind="clue", ref="日志")
    assert_intent("query·事件（刚才发生了什么）", "刚才发生了什么", "query",
                  kind="event", ref="刚才")
    assert_intent("query·自身（SAN 多少）", "我的SAN是多少", "query", kind="self", ref="我")
    assert_intent("query·自身（还剩多少血）", "我还有多少血", "query", kind="self", ref="我")
    assert_intent("query·自身（我是谁）", "我是谁", "query", kind="self", ref="我")
    assert_intent("query·unknown（这是什么）", "这是什么", "query",
                  kind="unknown", ref="这")
    assert_intent("query·unknown（多少）", "这里有多少人", "query",
                  kind="unknown", ref="这里")
    assert_intent("query·问句语气（吗）", "你吃了吗", "query",
                  kind="unknown", ref="你吃了")


def test_action() -> None:
    assert_intent("action·打开门", "打开门", "action", verb="打开", target="门")
    assert_intent("action·我推开木门", "我推开木门", "action", verb="推开", target="木门")
    assert_intent("action·搜查书房", "搜查书房", "action", verb="搜查", target="书房")
    assert_intent("action·看看四周", "我看看四周", "action", verb="看看", target="四周")
    assert_intent("action·助词（推开了门）", "我推开了门", "action", verb="推开", target="门")
    assert_intent("action·标点截断", "打开门，看看里面", "action", verb="打开", target="门")
    assert_intent("action·把字句", "把门打开", "action", verb="打开", target="门")
    assert_intent("action·攻击", "攻击老周", "action", verb="攻击", target="老周")
    assert_intent("action·使用", "使用手电筒", "action", verb="使用", target="手电筒")
    assert_intent("action·进入", "走进走廊", "action", verb="走进", target="走廊")
    assert_intent("action·拿起", "我拿起手电筒", "action", verb="拿起", target="手电筒")
    assert_intent("action·听", "听门外", "action", verb="听", target="门外")
    assert_intent("action·放进", "把钥匙放进包里", "action", verb="放进", target="包里")
    assert_intent("action·跑向", "我跑向门口", "action", verb="跑向", target="门口")
    assert_intent("action·优先级低于 query", "打开门后有什么", "query",
                  kind="item", ref="门后")
    assert_intent("action·query 仍压过动作（查看）", "我查看门后有什么", "query",
                  kind="item", ref="门后")


def test_clarify() -> None:
    assert_intent("clarify·空输入", "", "clarify")
    assert_intent("clarify·纯空白", "   ", "clarify")
    assert_intent("clarify·纯标点", "……", "clarify")
    assert_intent("clarify·单个语气词", "嗯", "clarify")
    assert_intent("clarify·裸名词不猜", "门", "clarify")
    assert_intent("clarify·非文本 None", None, "clarify")
    assert_intent("clarify·非文本数字", 123, "clarify")
    assert_intent("clarify·非文本列表", ["打开门"], "clarify")


# ============================================================
# 重复一致 / JSON / 无状态
# ============================================================
def test_consistency_and_json() -> None:
    repeated = ["阿七是谁", "打开门", "// 场外", "系统规则", "嗯"]
    for text in repeated:
        dumps = [json.dumps(parse_intent(text), ensure_ascii=False, sort_keys=True)
                 for _ in range(3)]
        check(f"重复一致：{text!r}", len(set(dumps)) == 1, f"got={dumps}")

    samples = [
        "// 我出去一下", "规则里怎么说", "你是不是AI", "阿七是谁", "谁在门外",
        "我带了什么", "码头在哪", "有什么线索", "刚才发生了什么", "我的SAN是多少",
        "打开门", "我推开了门", "把门打开", "我看看四周", "打开门后有什么",
        "嗯", "", "//", 123, None,
    ]
    json_ok = True
    json_detail = ""
    for text in samples:
        result = parse_intent(text)
        try:
            dumped = json.dumps(result, ensure_ascii=False, sort_keys=True)
            loaded = json.loads(dumped)
        except (TypeError, ValueError) as exc:
            json_ok = False
            json_detail = f"{text!r}: {exc}"
            break
        if loaded != result:
            json_ok = False
            json_detail = f"{text!r}: roundtrip mismatch"
            break
    check("JSON 可序列化并往返一致（含非文本/空输入）", json_ok, json_detail)

    first = parse_intent("打开门")
    second = parse_intent("打开门")
    check("每次返回新 dict（不共享可变对象）",
          first is not second
          and first["action"] is not second["action"]
          and first["query"] is not second["query"],
          f"id(first)={id(first)} id(second)={id(second)}")
    first["action"]["target"] = "被篡改"
    check("改返回值不污染下一次解析",
          parse_intent("打开门")["action"]["target"] == "门",
          str(parse_intent("打开门")))


def test_no_state_and_stdlib() -> None:
    globals_before = {name: id(value) for name, value in vars(intent_api).items()}
    for _ in range(3):
        for text in ("阿七是谁", "打开门", "// 场外", "嗯", "我的SAN是多少"):
            parse_intent(text)
    globals_after = {name: id(value) for name, value in vars(intent_api).items()}
    check("无状态：模块全局键与对象 id 不变",
          globals_before == globals_after,
          f"before={sorted(globals_before)} after={sorted(globals_after)}")

    new_modules = set(sys.modules) - _MODULES_BEFORE_IMPORT
    forbidden_hits = sorted(
        name for name in new_modules
        if name in {"main", "engine.state_store", "state_store"}
        or name == "coc" or name.startswith("coc.")
    )
    check("未 import coc / main / state_store", not forbidden_hits,
          f"new_forbidden={forbidden_hits}")

    tree = ast.parse(ENGINE_FILE.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    roots = {name.split(".")[0] for name in imported}
    forbidden = {"coc", "main", "state_store"}
    check("源码只 import 标准库（无 coc/main/state_store）",
          not (roots & forbidden) and roots <= {"__future__", "re"},
          f"imports={sorted(imported)}")


def main() -> int:
    print("A4.2 L1 输入意图解析测试：")
    test_ooc()
    test_meta()
    test_query()
    test_action()
    test_clarify()
    test_consistency_and_json()
    test_no_state_and_stdlib()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
