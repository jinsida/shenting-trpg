# -*- coding: utf-8 -*-
"""A4.3 原语 schema / envelope 测试（2026-12-12；item_appeared 拆分 2026-12-13）。

覆盖约定 §一.2 / §二.1：
  1. 合法 item_appeared（item_name 必填；brief / place 可选）与其余 13 类原语；
  2. 非法 hp=7 / inventory / current_location / location / san / possessions
     （含嵌套与大写键）；
  3. 缺字段 / 未知 type / 非 JSON / 非对象 / 字段类型错；
  4. 合法 envelope（dict / JSON 文本 / bytes / 空 events / null 字段）；
  5. 非法 envelope（非 JSON / 非对象 / narrative 类型 / events 类型 / 缺键 /
     事件内错误 / 独立 check_request / outcome_claim 错误）；
  6. 重复校验一致、入参不被修改、输出 JSON 可序列化；
  7. 无状态、仅标准库、不 import coc / main / state_store。

运行：``python -B tests/test_event_schema.py``
只依赖 engine.event_schema；不装配引擎、不联网、不写存档/日志、不碰端口。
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

import engine.event_schema as event_schema  # noqa: E402
from engine.event_schema import (  # noqa: E402
    EVENT_TYPES,
    validate_envelope,
    validate_event,
)

RESULTS: list[tuple[str, bool, str]] = []
ENGINE_FILE = ROOT / "engine" / "event_schema.py"

EXPECTED_TYPES = {
    "item_appeared",
    "acquire_item",
    "drop_item",
    "change_hp",
    "change_san",
    "change_mp",
    "advance_time",
    "change_location",
    "register_entity",
    "register_clue",
    "check_request",
    "outcome_claim",
    "move",
    "open",
}
ENVELOPE_KEYS = {"ok", "errors", "envelope"}
EVENT_RESULT_KEYS = {"ok", "errors", "event", "envelope"}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _brief(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)[:240]
    except (TypeError, ValueError):
        return str(value)[:240]


def ok_event(name: str, event: dict) -> None:
    result = validate_event(event)
    good = (
        isinstance(result, dict)
        and set(result) == EVENT_RESULT_KEYS
        and result["ok"] is True
        and result["errors"] == []
        and result["event"] == event
        and result["envelope"] == event
        and result["event"] is not event
    )
    check(name, good, _brief(result))


def bad_event(name: str, event, needle: str = "") -> None:
    result = validate_event(event)
    errors = result.get("errors") if isinstance(result, dict) else None
    good = (
        isinstance(result, dict)
        and set(result) == EVENT_RESULT_KEYS
        and result["ok"] is False
        and isinstance(errors, list)
        and bool(errors)
        and all(isinstance(error, str) for error in errors)
        and result["event"] is None
        and result["envelope"] is None
        and (not needle or any(needle in error for error in errors))
    )
    check(name, good, _brief(result))


def ok_envelope(name: str, raw) -> dict:
    result = validate_envelope(raw)
    good = (
        isinstance(result, dict)
        and set(result) == ENVELOPE_KEYS
        and result["ok"] is True
        and result["errors"] == []
        and isinstance(result["envelope"], dict)
    )
    check(name, good, _brief(result))
    return result["envelope"] if good else {}


def bad_envelope(name: str, raw, needle: str = "") -> None:
    result = validate_envelope(raw)
    errors = result.get("errors") if isinstance(result, dict) else None
    good = (
        isinstance(result, dict)
        and set(result) == ENVELOPE_KEYS
        and result["ok"] is False
        and isinstance(errors, list)
        and bool(errors)
        and all(isinstance(error, str) for error in errors)
        and result["envelope"] is None
        and (not needle or any(needle in error for error in errors))
    )
    check(name, good, _brief(result))


# ============================================================
# 1. 合法原语：全部 14 类
# ============================================================
def test_valid_events() -> None:
    print("-- 合法原语 --")

    check("EVENT_TYPES 恰为约定 14 类且无重复",
          isinstance(EVENT_TYPES, tuple)
          and len(EVENT_TYPES) == 14
          and set(EVENT_TYPES) == EXPECTED_TYPES,
          f"types={EVENT_TYPES}")

    ok_event("合法 change_hp(delta=-3)",
             {"type": "change_hp", "delta": -3, "cause": "attack"})
    ok_event("合法 change_hp(delta=+2)（治疗）",
             {"type": "change_hp", "delta": 2, "cause": "heal"})
    ok_event("合法 item_appeared（只给 item_name）",
             {"type": "item_appeared", "item_name": "旧铜钥匙"})
    ok_event("合法 item_appeared（带 brief/place）",
             {"type": "item_appeared", "item_name": "煤油灯",
              "brief": "底座有锈斑", "place": "地窖"})
    ok_event("合法 item_appeared（可选字段显式 null = 未提供）",
             {"type": "item_appeared", "item_name": "麻绳",
              "brief": None, "place": None})
    ok_event("合法 acquire_item",
             {"type": "acquire_item", "item_name": "旧铜钥匙",
              "source": "pickup", "reason": "从抽屉里取出"})
    ok_event("合法 drop_item",
             {"type": "drop_item", "item_name": "空水壶"})
    ok_event("合法 change_san(delta=-5)",
             {"type": "change_san", "delta": -5, "cause": "见异象"})
    ok_event("合法 advance_time",
             {"type": "advance_time", "action_type": "substantial",
              "reason": "沿街走到码头"})
    ok_event("合法 change_location",
             {"type": "change_location", "place": "灰港码头"})
    ok_event("合法 register_entity",
             {"type": "register_entity", "name": "海鸥旅社",
              "etype": "place", "brief": "主街北段两层木楼"})
    ok_event("合法 register_clue",
             {"type": "register_clue", "name": "门槛外的深色印子",
              "content": "干涸成壳、带铁锈腥气"})
    ok_event("合法 check_request",
             {"type": "check_request", "skill": "侦查",
              "difficulty": "常规", "reason": "门缝里有拖痕"})
    ok_event("合法 check_request（不带 difficulty）",
             {"type": "check_request", "skill": "幸运"})
    ok_event("合法 outcome_claim",
             {"type": "outcome_claim", "claimed": "success",
              "text": "你成功了"})
    ok_event("合法 move",
             {"type": "move", "to": "旅社前台"})
    ok_event("合法 open",
             {"type": "open", "target": "木门", "method": "推"})
    ok_event("合法事件可带未知扩展字段（非禁用状态字段）",
             {"type": "advance_time", "action_type": "brief",
              "reason": "原地观察", "confidence": 0.9})
    ok_event("禁用词只出现在值里（不误伤）",
             {"type": "advance_time", "action_type": "brief",
              "reason": "hp 归零的传闻"})


# ============================================================
# 2. 非法：最终状态字段
# ============================================================
def test_forbidden_state_fields() -> None:
    print("-- 最终状态字段（结果值）--")

    bad_event("拒绝 hp=7", {"type": "change_hp", "delta": -3, "hp": 7}, "hp")
    bad_event("拒绝 inventory=[...]",
              {"type": "acquire_item", "item_name": "铜钥匙",
               "inventory": ["铜钥匙"]}, "inventory")
    bad_event("拒绝 current_location",
              {"type": "move", "to": "码头",
               "current_location": "码头"}, "current_location")
    bad_event("拒绝 location（含 change_location）",
              {"type": "change_location", "place": "码头",
               "location": "码头"}, "location")
    bad_event("拒绝 san=55",
              {"type": "change_san", "delta": -5, "san": 55}, "san")
    bad_event("拒绝 possessions=[...]",
              {"type": "acquire_item", "item_name": "铜钥匙",
               "possessions": ["铜钥匙"]}, "possessions")
    bad_event("拒绝嵌套禁用字段（payload.inventory）",
              {"type": "acquire_item", "item_name": "铜钥匙",
               "payload": {"inventory": []}}, "payload.inventory")
    bad_event("拒绝禁用字段大小写变体（HP）",
              {"type": "change_hp", "delta": -1, "HP": 7}, "HP")
    bad_event("拒绝列表内嵌套禁用字段",
              {"type": "acquire_item", "item_name": "铜钥匙",
               "payload": [{"possessions": ["铜钥匙"]}]},
              "payload.0.possessions")


# ============================================================
# 3. 非法：缺字段 / 未知 type / 非对象 / 类型错
# ============================================================
def test_invalid_events() -> None:
    print("-- 非法原语 --")

    bad_event("缺字段 acquire_item.item_name",
              {"type": "acquire_item"}, "missing_field: item_name")
    bad_event("缺字段 item_appeared.item_name",
              {"type": "item_appeared"}, "missing_field: item_name")
    bad_event("item_appeared 空 item_name",
              {"type": "item_appeared", "item_name": "   "},
              "invalid_field: item_name")
    bad_event("item_appeared 的 brief 不是字符串",
              {"type": "item_appeared", "item_name": "煤油灯",
               "brief": 7}, "invalid_field: brief")
    bad_event("item_appeared 的 place 不是字符串",
              {"type": "item_appeared", "item_name": "煤油灯",
               "place": ["地窖"]}, "invalid_field: place")
    bad_event("item_appeared 仍拒绝最终状态字段 possessions",
              {"type": "item_appeared", "item_name": "煤油灯",
               "possessions": ["煤油灯"]}, "forbidden_state_field: possessions")
    bad_event("缺字段 change_hp.delta",
              {"type": "change_hp"}, "missing_field: delta")
    bad_event("缺字段 register_entity.etype",
              {"type": "register_entity", "name": "灯塔"},
              "missing_field: etype")
    bad_event("缺字段 check_request.skill",
              {"type": "check_request", "difficulty": "常规"},
              "missing_field: skill")
    bad_event("缺字段 move.to", {"type": "move"}, "missing_field: to")
    bad_event("缺字段 open.target", {"type": "open"}, "missing_field: target")

    bad_event("delta 是字符串",
              {"type": "change_hp", "delta": "-3"}, "invalid_field: delta")
    bad_event("delta=0（不是一次变更）",
              {"type": "change_hp", "delta": 0}, "invalid_field: delta")
    bad_event("delta=True（bool 不是 int 语义）",
              {"type": "change_san", "delta": True}, "invalid_field: delta")
    bad_event("空 item_name",
              {"type": "drop_item", "item_name": "   "},
              "invalid_field: item_name")

    bad_event("未知 type", {"type": "teleport", "to": "灯塔"},
              "unknown_event_type: teleport")
    bad_event("缺 type", {"delta": -3}, "missing_field: type")
    bad_event("type 不是字符串", {"type": 7}, "missing_field: type")

    bad_event("register_entity 非法 etype",
              {"type": "register_entity", "name": "灯塔",
               "etype": "monster"}, "invalid_enum: etype")
    bad_event("advance_time 非法 action_type",
              {"type": "advance_time", "action_type": "move"},
              "invalid_enum: action_type")
    bad_event("check_request 非法 difficulty",
              {"type": "check_request", "skill": "侦查",
               "difficulty": "地狱"}, "invalid_enum: difficulty")
    bad_event("outcome_claim 非法 claimed",
              {"type": "outcome_claim", "claimed": "win"},
              "invalid_enum: claimed")

    bad_event("事件不是 dict（字符串）", "acquire_item",
              "event_not_object")
    bad_event("事件不是 dict（None）", None, "event_not_object")
    bad_event("事件不是 dict（列表）", [], "event_not_object")


# ============================================================
# 4. 合法 envelope
# ============================================================
def test_valid_envelopes() -> None:
    print("-- 合法 envelope --")

    env = {
        "narrative": "你推开木门，海风灌进来。",
        "events": [
            {"type": "change_hp", "delta": -1, "cause": "木刺"},
            {"type": "move", "to": "门厅"},
        ],
        "check_request": {"skill": "侦查", "difficulty": "常规",
                          "reason": "门缝里有拖痕"},
        "outcome_claim": {"claimed": "success", "text": "你成功了"},
    }
    normalized = ok_envelope("合法 envelope（dict，events + 两独立字段）", env)
    check("envelope 保留 narrative/events/check_request/outcome_claim",
          normalized.get("narrative") == env["narrative"]
          and len(normalized.get("events") or []) == 2
          and normalized.get("check_request") == env["check_request"]
          and normalized.get("outcome_claim") == env["outcome_claim"],
          _brief(normalized))
    check("独立 check_request 不注入 type（保持输入形状）",
          "type" not in (normalized.get("check_request") or {}),
          _brief(normalized.get("check_request")))

    text = json.dumps(env, ensure_ascii=False)
    ok_envelope("合法 envelope（JSON 文本）", text)
    ok_envelope("合法 envelope（UTF-8 bytes）", text.encode("utf-8"))

    empty = {"narrative": "屋里很静。", "events": [],
             "check_request": None, "outcome_claim": None}
    normalized_empty = ok_envelope("合法 envelope（空 events + null 字段）", empty)
    check("空 events 归一化为 []",
          normalized_empty.get("events") == []
          and normalized_empty.get("check_request") is None
          and normalized_empty.get("outcome_claim") is None,
          _brief(normalized_empty))

    event_side = {
        "narrative": "骰子给你。",
        "events": [
            {"type": "check_request", "skill": "幸运"},
            {"type": "outcome_claim", "claimed": "failure",
             "text": "失败了"},
        ],
        "check_request": None,
        "outcome_claim": None,
    }
    ok_envelope("合法 envelope（check_request/outcome_claim 只出现在 events）",
                event_side)


# ============================================================
# 5. 非法 envelope
# ============================================================
def test_invalid_envelopes() -> None:
    print("-- 非法 envelope --")

    bad_envelope("非 JSON 文本", "not json {", "invalid_json")
    bad_envelope("JSON 是列表", "[]", "envelope_not_object")
    bad_envelope("JSON 是 null", "null", "envelope_not_object")
    bad_envelope("非 dict/str 输入（整数）", 123, "envelope_not_object")
    bad_envelope("非 dict/str 输入（None）", None, "envelope_not_object")

    base = {"narrative": "n", "events": [],
            "check_request": None, "outcome_claim": None}

    missing = dict(base)
    missing.pop("check_request")
    bad_envelope("缺键 check_request", missing, "missing_key: check_request")

    bad = dict(base)
    bad["narrative"] = 7
    bad_envelope("narrative 不是 str", bad, "invalid_key: narrative")

    bad = dict(base)
    bad["events"] = {"type": "move", "to": "码头"}
    bad_envelope("events 不是 list", bad, "invalid_key: events")

    bad = dict(base)
    bad["events"] = [
        {"type": "move", "to": "门厅"},
        {"type": "change_hp", "delta": -1, "hp": 7},
    ]
    bad_envelope("events[1] 带最终状态字段", bad,
                 "events[1].forbidden_state_field: hp")

    bad = dict(base)
    bad["events"] = [{"type": "acquire_item"}]
    bad_envelope("events[0] 缺必填字段", bad,
                 "events[0].missing_field: item_name")

    bad = dict(base)
    bad["check_request"] = {"difficulty": "常规"}
    bad_envelope("独立 check_request 缺 skill", bad,
                 "check_request.missing_field: skill")

    bad = dict(base)
    bad["check_request"] = {"type": "outcome_claim", "claimed": "success"}
    bad_envelope("独立 check_request 的 type 冲突", bad,
                 "check_request.type_mismatch")

    bad = dict(base)
    bad["check_request"] = ["skill"]
    bad_envelope("独立 check_request 不是对象", bad,
                 "invalid_key: check_request")

    bad = dict(base)
    bad["outcome_claim"] = {"claimed": "win"}
    bad_envelope("独立 outcome_claim 非法 claimed", bad,
                 "outcome_claim.invalid_enum: claimed")

    bad = dict(base)
    bad["outcome_claim"] = {"type": "check_request", "skill": "侦查"}
    bad_envelope("独立 outcome_claim 的 type 冲突", bad,
                 "outcome_claim.type_mismatch")

    bad = dict(base)
    bad["events"] = [{"type": "teleport"}]
    bad_envelope("events 内有未知 type", bad,
                 "events[0].unknown_event_type: teleport")


# ============================================================
# 6. 重复一致 / 入参不变 / JSON 可序列化
# ============================================================
def test_consistency_and_purity() -> None:
    print("-- 一致性与纯度 --")

    event = {"type": "acquire_item", "item_name": "铜钥匙",
             "source": "pickup"}
    snapshot = json.loads(json.dumps(event, ensure_ascii=False))
    results = [validate_event(event) for _ in range(3)]
    check("同一事件重复校验结果一致",
          results[0] == results[1] == results[2],
          _brief([results[0], results[1], results[2]]))
    check("校验不修改入参事件",
          event == snapshot, _brief(event))
    check("返回事件是副本（不是同一对象）",
          results[0]["event"] is not event,
          f"id(result)={id(results[0]['event'])} id(input)={id(event)}")

    bad_event_repeat = [validate_event({"type": "change_hp", "delta": -1,
                                        "inventory": []})
                        for _ in range(3)]
    check("同一非法事件重复校验错误一致",
          bad_event_repeat[0] == bad_event_repeat[1] == bad_event_repeat[2],
          _brief(bad_event_repeat[0]))

    envelope = {
        "narrative": "你推门。",
        "events": [{"type": "open", "target": "门"}],
        "check_request": None,
        "outcome_claim": None,
    }
    envelope_snapshot = json.loads(json.dumps(envelope, ensure_ascii=False))
    first = validate_envelope(envelope)
    second = validate_envelope(envelope)
    check("同一 envelope 重复校验结果一致",
          first == second, _brief([first, second]))
    check("校验不修改入参 envelope",
          envelope == envelope_snapshot, _brief(envelope))
    check("返回 envelope 的 events 是新列表/新 dict",
          first["envelope"]["events"] is not envelope["events"]
          and first["envelope"]["events"][0] is not envelope["events"][0],
          _brief(first))

    serializable = (
        json.dumps(results[0], ensure_ascii=False)
        and json.dumps(first, ensure_ascii=False)
        and json.dumps(validate_envelope("not json"), ensure_ascii=False)
    )
    check("所有返回可 JSON 序列化", bool(serializable))


# ============================================================
# 7. 无状态 / 仅标准库
# ============================================================
def test_no_state_and_stdlib() -> None:
    print("-- 无状态 / 标准库 --")

    globals_before = {name: id(value) for name, value in vars(event_schema).items()}
    sample_event = {"type": "change_hp", "delta": -1}
    sample_envelope = {
        "narrative": "n",
        "events": [sample_event],
        "check_request": {"skill": "侦查"},
        "outcome_claim": None,
    }
    for _ in range(3):
        validate_event(sample_event)
        validate_envelope(sample_envelope)
    globals_after = {name: id(value) for name, value in vars(event_schema).items()}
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
    check("源码只 import 标准库（json）",
          not (roots & {"coc", "main", "state_store"})
          and roots <= {"__future__", "json"},
          f"imports={sorted(imported)}")


def main() -> int:
    print("A4.3 原语 schema / envelope 测试：")
    test_valid_events()
    test_forbidden_state_fields()
    test_invalid_events()
    test_valid_envelopes()
    test_invalid_envelopes()
    test_consistency_and_purity()
    test_no_state_and_stdlib()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
