# -*- coding: utf-8 -*-
"""A1 接口 AI 骨架测试（2026-12-12）。

覆盖契约 §5：
  1. 正例：成功 / 失败 / 大成功 / 大失败 / 检定通过 / 检定失败 / 没通过 / 交棒；
  2. 负例：假设句（「如果你成功」）、猜测句、问句、否定句、无结果词叙事、空草稿；
  3. 重复检测同一草稿结果一致；
  4. 事件可 JSON 序列化；
  5. 不写状态 / 不读 history / 不 import coc/main / 纯标准库；
  6. A1.5 observe 数据结构：数量/类型/span 对齐、span 合法、载荷不含正文。

运行：``python -B tests/test_interface_ai.py``
只依赖 engine.interface_ai；不装配引擎、不联网、不写存档/日志。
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
from engine.interface_ai import InterfaceEvent, inspect  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
ENGINE_FILE = ROOT / "engine" / "interface_ai.py"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def span_of(draft: str, needle: str) -> list[int]:
    start = draft.index(needle)
    return [start, start + len(needle)]


def events_of(events: list[InterfaceEvent], etype: str) -> list[InterfaceEvent]:
    return [e for e in events if e.type == etype]


def one(events: list[InterfaceEvent], etype: str) -> InterfaceEvent | None:
    hits = events_of(events, etype)
    return hits[0] if hits else None


def assert_claim(name: str, draft: str, claimed: str, needle: str) -> None:
    """单结果词正例：唯一 outcome_claim，claimed/text/span 三者对齐。"""
    events = inspect(draft)
    claim = one(events, "outcome_claim")
    expected_span = span_of(draft, needle)
    ok = (
        isinstance(events, list)
        and len(events) == 1
        and claim is not None
        and claim.payload.get("claimed") == claimed
        and claim.payload.get("text") == needle
        and claim.payload.get("source_span") == expected_span
        and claim.source_span == expected_span
        and claim.confidence == 1.0
    )
    detail = ""
    if not ok:
        detail = f"events={[e.to_dict() for e in events]} expected={claimed}@{expected_span}"
    check(name, ok, detail)


def test_positives() -> None:
    assert_claim("正例·成功（成功了 → success）",
                 "你伸手去推门。你成功了。", "success", "成功了")
    assert_claim("正例·失败（失败 → failure）",
                 "门纹丝不动，你失败了。", "failure", "失败")
    assert_claim("正例·大成功（大成功 → great_success）",
                 "你大成功，门应声而开。", "great_success", "大成功")
    assert_claim("正例·大失败（大失败 → great_failure）",
                 "你大失败，脚下一空。", "great_failure", "大失败")
    assert_claim("正例·检定通过（→ check_pass）",
                 "检定通过。", "check_pass", "检定通过")
    assert_claim("正例·检定失败（→ check_fail，不被「失败」抢先）",
                 "检定失败。", "check_fail", "检定失败")
    assert_claim("正例·没通过（→ not_passed）",
                 "你试了几次，没通过。", "not_passed", "没通过")
    assert_claim("正例·没过（→ not_passed）",
                 "你没过。", "not_passed", "没过")

    draft = "门后很安静。\n//骰子给你 聆听 常规"
    events = inspect(draft)
    req = one(events, "check_request")
    handoff = one(events, "handoff_ok")
    expected_span = span_of(draft, "//骰子给你")
    check("正例·交棒：check_request + handoff_ok，无 outcome_claim",
          req is not None
          and handoff is not None
          and not events_of(events, "outcome_claim")
          and req.payload.get("marker") == "//骰子给你"
          and req.payload.get("source_span") == expected_span
          and req.source_span == expected_span
          and handoff.payload.get("marker") == "//骰子给你"
          and handoff.source_span == expected_span,
          str([e.to_dict() for e in events]))

    draft_fw = "／／骰子给你"
    events_fw = inspect(draft_fw)
    check("正例·全角交棒标记（／／骰子给你）",
          one(events_fw, "check_request") is not None
          and one(events_fw, "handoff_ok") is not None,
          str([e.to_dict() for e in events_fw]))

    draft_mixed = "你成功了。\n//骰子给你"
    events_mixed = inspect(draft_mixed)
    check("正例·结果声明 + 交棒标记：有 outcome_claim / check_request，无 handoff_ok",
          one(events_mixed, "outcome_claim") is not None
          and one(events_mixed, "check_request") is not None
          and one(events_mixed, "handoff_ok") is None,
          str([e.to_dict() for e in events_mixed]))


def test_negatives() -> None:
    cases = [
        ("负例·假设句（如果你成功了）",
         "如果你成功了，门就会开。"),
        ("负例·假设句（要是失败）",
         "要是失败，我们就从后门走。"),
        ("负例·猜测句（可能失败了）",
         "你可能失败了。"),
        ("负例·反事实（差点失败）",
         "他差点失败。"),
        ("负例·问句（你成功了吗？）",
         "你成功了吗？"),
        ("负例·否定句（没有大成功）",
         "没有大成功，只是勉强过关。"),
        ("负例·无结果词叙事",
         "门后传来脚步声，走廊尽头有光。"),
        ("负例·只有「成功」名词、无结果词",
         "他讲起自己成功的往事。"),
        ("负例·空草稿",
         ""),
        ("负例·纯空白草稿",
         "   \n\t "),
        ("负例·非文本输入（None）",
         None),
    ]
    for name, draft in cases:
        events = inspect(draft)
        check(name, events == [], str([e.to_dict() for e in (events or [])]))


def test_consistency_and_json() -> None:
    draft = "你成功了。\n//骰子给你 侦查 常规"
    first = [e.to_dict() for e in inspect(draft)]
    same = True
    for _ in range(5):
        if [e.to_dict() for e in inspect(draft)] != first:
            same = False
            break
    check("重复检测同一草稿结果一致（6 次）", same, str(first))

    events = inspect(draft)
    try:
        raw = json.dumps([e.to_dict() for e in events], ensure_ascii=False)
        back = json.loads(raw)
        ok = isinstance(raw, str) and back == first
        detail = raw[:180] if not ok else ""
    except (TypeError, ValueError) as exc:  # 不可序列化即失败，报原文
        ok = False
        detail = f"{type(exc).__name__}: {exc}"
    check("事件可 JSON 序列化（json.dumps → loads 往返一致）", ok, detail)

    fields_ok = all(
        hasattr(e, "type") and hasattr(e, "payload")
        and hasattr(e, "confidence") and hasattr(e, "source_span")
        and e.payload.get("source_span") == e.source_span
        for e in events
    )
    check("InterfaceEvent 四字段齐全，payload.source_span 与事件字段一致",
          fields_ok, str([e.to_dict() for e in events]))


def _observe_record(events: list[InterfaceEvent], draft: str, pending=None) -> dict:
    """A1.5 观测载荷（与 `engine/game_loop.py::_rc_finalize` 同形）。

    只含事件数量/类型/span 与草稿长度——**不含草稿正文**：观测不得把叙事
    带进 trace（除数量/位置外零文本）。引擎侧同字段名，测试不接引擎。
    """
    return {
        "n": len(events),
        "types": [e.type for e in events],
        "spans": [e.source_span for e in events],
        "draft_len": len(draft),
        "pending": bool(pending),
    }


def test_observe_record_shape() -> None:
    """observe-only 数据结构：数量/类型/span 对齐、span 合法、载荷无正文。"""
    draft = "门后很安静。\n你成功了。\n//骰子给你 侦查 常规"
    pending = {"skill": "侦查", "difficulty": "常规"}
    events = inspect(draft, pending_check=pending)
    record = _observe_record(events, draft, pending=pending)

    keys_ok = set(record) == {"n", "types", "spans", "draft_len", "pending"}
    try:
        back = json.loads(json.dumps(record, ensure_ascii=False))
        json_ok = back == record
        json_err = ""
    except (TypeError, ValueError) as exc:  # 不可序列化即失败，报原文
        json_ok = False
        json_err = f"{type(exc).__name__}: {exc}"
    check("observe·载荷五字段齐全且可 JSON 序列化",
          keys_ok and json_ok,
          json_err or str(record))

    check("observe·数量/类型/span 与事件逐项对齐（n=2：结果声明 + 交棒）",
          record["n"] == 2
          and record["n"] == len(events)
          and record["types"] == [e.type for e in events]
          and record["types"] == ["outcome_claim", "check_request"]
          and record["spans"] == [e.source_span for e in events]
          and record["draft_len"] == len(draft)
          and record["pending"] is True,
          str(record))

    legal_spans = all(
        isinstance(s, list) and len(s) == 2
        and all(isinstance(i, int) for i in s)
        and 0 <= s[0] < s[1] <= len(draft)
        and e.payload.get("source_span") == s
        for e, s in zip(events, record["spans"])
    )
    check("observe·span 为草稿内合法半开区间，且与 payload 同值",
          legal_spans, str(record["spans"]))

    raw = json.dumps(record, ensure_ascii=False)
    check("observe·载荷不含草稿正文（只有数量/类型/位置）",
          not any(needle in raw for needle in
                  ("门后很安静", "你成功了", "骰子给你", draft)),
          raw[:180])

    empty = _observe_record(inspect(""), "")
    check("observe·空草稿 → n=0 / 空 types / 空 spans",
          empty["n"] == 0 and empty["types"] == [] and empty["spans"] == []
          and empty["draft_len"] == 0 and empty["pending"] is False,
          str(empty))


def test_no_state_and_no_forbidden_imports() -> None:
    draft = "你成功了。\n//骰子给你 侦查 常规"
    state_digest = {"pc": {"hp": 10, "san": 60}, "entities": 2, "items": ["钥匙"]}
    pending_check = {"skill": "侦查", "difficulty": "常规"}
    last_check_result = {"roll": 42, "success_level": "success"}
    before = json.dumps([state_digest, pending_check, last_check_result],
                        ensure_ascii=False, sort_keys=True)
    inspect(draft,
            pending_check=pending_check,
            last_check_result=last_check_result,
            state_digest=state_digest)
    after = json.dumps([state_digest, pending_check, last_check_result],
                       ensure_ascii=False, sort_keys=True)
    check("不碰状态：pending_check / last_check_result / state_digest 原样",
          before == after, "before != after")

    new_modules = set(sys.modules) - _MODULES_BEFORE_IMPORT
    forbidden_hits = sorted(
        name for name in new_modules
        if name in {"main", "engine.state_store", "state_store"}
        or name == "coc" or name.startswith("coc.")
    )
    check("未 import coc / main / state_store",
          not forbidden_hits,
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
          not (roots & forbidden) and roots <= {"__future__", "re", "dataclasses"},
          f"imports={sorted(imported)}")


def main() -> int:
    print("A1 接口 AI 测试：")
    test_positives()
    test_negatives()
    test_consistency_and_json()
    test_observe_record_shape()
    test_no_state_and_no_forbidden_imports()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
