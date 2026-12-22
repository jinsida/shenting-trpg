# -*- coding: utf-8 -*-
"""A4.4 工具调用 → 原语事件桥测试（2026-12-12）。

覆盖约定 §一.3 / §二.1：
  1. 6 类映射 / 8 个工具名（change_hp / acquire_item×2 / advance_time /
     register_entity / register_clue / check_request×2）；
  2. 合法映射逐字相等，且全部通过 ``event_schema.validate_event``；
  3. 非法参数（缺字段 / 类型错 / 枚举错 / args 非对象）→ None + errors；
  4. 未知工具（含未纳入首批的 coc__san_check / gen__register_content）→ None；
  5. 无状态：入参不被修改、模块全局不变、不 import coc/main/state_store、
     源码无 open/IO；
  6. 事件日志字段：module=event_runtime、event=event、detail 为
     ``{"tool","event"}`` JSON；只记合法事件；异常/bus 缺失不抛；
  7. game_loop 接线：工具循环调用一次、且是 helper 内惰性 import（开关法）。

运行：``python -B tests/test_event_bridge.py``
只依赖 engine.event_bridge / engine.event_schema；不装配引擎、不联网、
不写存档/日志、不碰端口。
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

import engine.event_bridge as event_bridge  # noqa: E402
from engine.event_bridge import (  # noqa: E402
    MAPPED_TOOLS,
    TRACE_EVENT,
    TRACE_MODULE,
    observe_tool_call,
    tool_call_to_event,
    tool_call_to_event_checked,
)
from engine.event_schema import EVENT_TYPES, validate_event  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
BRIDGE_FILE = ROOT / "engine" / "event_bridge.py"
LOOP_FILE = ROOT / "engine" / "game_loop.py"

EXPECTED_TOOLS = {
    "trunk__change_hp",
    "trunk__add_possession",
    "gen__acquire_item",
    "gen__advance_time",
    "gen__register_entity",
    "gen__register_clue",
    "coc__offer_dice",
    "coc__check",
}
CHECKED_KEYS = {"ok", "errors", "event"}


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


def mapped(name: str, args: dict, result=None) -> dict:
    event = tool_call_to_event(name, args, result)
    ok = (
        isinstance(event, dict)
        and validate_event(event)["ok"] is True
        and event is not args
    )
    check(f"映射 {name} → {event.get('type') if isinstance(event, dict) else None}",
          ok, _brief(event))
    return event if isinstance(event, dict) else {}


def rejected(name: str, args, needle: str = "", result=None) -> None:
    checked = tool_call_to_event_checked(name, args, result)
    errors = checked.get("errors") if isinstance(checked, dict) else None
    good = (
        set(checked) == CHECKED_KEYS
        and checked["ok"] is False
        and isinstance(errors, list)
        and bool(errors)
        and all(isinstance(error, str) for error in errors)
        and checked["event"] is None
        and tool_call_to_event(name, args, result) is None
        and (not needle or any(needle in error for error in errors))
    )
    check(f"拒绝 {name} {_brief(args)}", good, _brief(checked))


class FakeBus:
    """最小 trace 记录器：只实现 observe_tool_call 需要的 trace。"""

    def __init__(self) -> None:
        self.records: list[dict] = []

    def trace(self, module: str, event: str, detail: str = "") -> None:
        self.records.append({"module": module, "event": event, "detail": detail})


class BrokenBus:
    def trace(self, module, event, detail=""):
        raise RuntimeError("trace backend down")


# ============================================================
# 1. 6 类映射 / 8 个工具名
# ============================================================
def test_mapping_table() -> None:
    print("-- 映射表 --")

    check("MAPPED_TOOLS 恰为首批 8 个工具名",
          isinstance(MAPPED_TOOLS, tuple)
          and len(MAPPED_TOOLS) == len(set(MAPPED_TOOLS)) == 8
          and set(MAPPED_TOOLS) == EXPECTED_TOOLS,
          f"tools={MAPPED_TOOLS}")

    events = [
        mapped("trunk__change_hp", {"delta": -3, "reason": "被木刺划伤"}),
        mapped("trunk__add_possession", {"name": "旧铜钥匙", "reason": "从抽屉取出"}),
        mapped("gen__acquire_item", {"item_name": "煤油灯", "source": "pickup"}),
        mapped("gen__advance_time", {"action_type": "substantial", "reason": "走到码头"}),
        mapped("gen__register_entity", {"etype": "npc", "name": "阿七",
                                        "brief": "旅社前台", "scope": "world"}),
        mapped("gen__register_clue", {"name": "门槛外的印子",
                                      "content": "干涸成壳", "prereqs": []}),
        mapped("coc__offer_dice", {"skill": "侦查", "difficulty": "常规",
                                   "count": 2, "reason": "门缝有拖痕"}),
        mapped("coc__check", {"skill": "幸运", "reason": "试试运气"}),
    ]
    types = [event.get("type") for event in events]
    check("6 类事件齐备（check_request/acquire_item 各两工具）",
          set(types) == {"change_hp", "acquire_item", "advance_time",
                         "register_entity", "register_clue", "check_request"}
          and types.count("acquire_item") == 2
          and types.count("check_request") == 2,
          f"types={types}")
    check("全部事件 type 在 event_schema.EVENT_TYPES 白名单内",
          all(event.get("type") in EVENT_TYPES for event in events),
          f"types={types}")

    check("change_hp 只带 delta（reason 不进事件）",
          events[0] == {"type": "change_hp", "delta": -3}, _brief(events[0]))
    check("trunk__add_possession 的 name → acquire_item.item_name",
          events[1] == {"type": "acquire_item", "item_name": "旧铜钥匙"},
          _brief(events[1]))
    check("gen__acquire_item 的 item_name 原样映射（source 不进事件）",
          events[2] == {"type": "acquire_item", "item_name": "煤油灯"},
          _brief(events[2]))
    check("advance_time 只带 action_type",
          events[3] == {"type": "advance_time", "action_type": "substantial"},
          _brief(events[3]))
    check("register_entity 带 name + etype（brief/scope 不进事件）",
          events[4] == {"type": "register_entity", "name": "阿七", "etype": "npc"},
          _brief(events[4]))
    check("register_clue 只带 name",
          events[5] == {"type": "register_clue", "name": "门槛外的印子"},
          _brief(events[5]))
    check("offer_dice 带 skill + difficulty（count/reason 不进事件）",
          events[6] == {"type": "check_request", "skill": "侦查",
                        "difficulty": "常规"}, _brief(events[6]))
    check("check 无 difficulty 时事件不带 difficulty 键",
          events[7] == {"type": "check_request", "skill": "幸运"},
          _brief(events[7]))

    check("difficulty 显式提供时原样保留",
          tool_call_to_event("coc__check",
                             {"skill": "侦查", "difficulty": "极难"})
          == {"type": "check_request", "skill": "侦查", "difficulty": "极难"})

    check("result 不参与映射（成功/失败/None 同事件）",
          tool_call_to_event("trunk__change_hp", {"delta": 2}, {"ok": True, "hp": 9})
          == tool_call_to_event("trunk__change_hp", {"delta": 2}, {"error": "拒绝"})
          == tool_call_to_event("trunk__change_hp", {"delta": 2}, None)
          == {"type": "change_hp", "delta": 2})


# ============================================================
# 2. 非法参数
# ============================================================
def test_invalid_mappings() -> None:
    print("-- 非法映射 --")

    rejected("trunk__change_hp", {}, "missing_field: delta")
    rejected("trunk__change_hp", {"delta": 0}, "invalid_field: delta")
    rejected("trunk__change_hp", {"delta": "-3"}, "invalid_field: delta")
    rejected("trunk__change_hp", {"delta": True}, "invalid_field: delta")
    rejected("trunk__change_hp", {"delta": None}, "invalid_field: delta")

    rejected("trunk__add_possession", {"reason": "只有理由"}, "missing_field: item_name")
    rejected("trunk__add_possession", {"name": "   "}, "invalid_field: item_name")

    rejected("gen__advance_time", {"action_type": "walk"}, "invalid_enum: action_type")
    rejected("gen__register_entity", {"name": "灯塔", "etype": "monster"},
             "invalid_enum: etype")
    rejected("gen__register_entity", {"name": "灯塔"}, "missing_field: etype")
    rejected("gen__register_clue", {"content": "没有名字"}, "missing_field: name")
    rejected("coc__check", {"difficulty": "常规"}, "missing_field: skill")
    rejected("coc__check", {"skill": "侦查", "difficulty": "地狱"},
             "invalid_enum: difficulty")
    rejected("coc__offer_dice", {"skill": ""}, "invalid_field: skill")

    for bad_args in (None, [], "{}", 3):
        rejected("trunk__change_hp", bad_args, "args_not_object")

    # 参数白名单：禁用状态字段只出现在 args 里，不得漏进事件。
    event = tool_call_to_event("gen__acquire_item",
                               {"item_name": "铜钥匙",
                                "inventory": ["铜钥匙"], "hp": 7})
    check("最终状态字段不随 args 漏进事件",
          event == {"type": "acquire_item", "item_name": "铜钥匙"},
          _brief(event))


# ============================================================
# 3. 未知工具
# ============================================================
def test_unknown_tools() -> None:
    print("-- 未知工具 --")

    for name in ("gen__register_content", "coc__san_check", "trunk__add_item",
                 "gen__use_ammo", "", "not_a_tool"):
        rejected(name, {"item_name": "x"}, "unknown_tool")

    rejected(None, {}, "unknown_tool")
    rejected(123, {}, "unknown_tool")


# ============================================================
# 4. 无状态 / 入参不变 / 无 IO
# ============================================================
def test_stateless_and_purity() -> None:
    print("-- 无状态 / 纯度 --")

    args = {"delta": -3, "reason": "被木刺划伤",
            "payload": {"nested": [1, 2, 3]}}
    result = {"ok": True, "hp": 7}
    args_snapshot = json.loads(json.dumps(args, ensure_ascii=False))
    result_snapshot = json.loads(json.dumps(result, ensure_ascii=False))

    first = tool_call_to_event("trunk__change_hp", args, result)
    second = tool_call_to_event("trunk__change_hp", args, result)
    check("同一调用重复映射结果一致", first == second, _brief([first, second]))
    check("映射返回新 dict（不是入参对象）", first is not args and first is not second)
    check("映射不修改 args", args == args_snapshot, _brief(args))
    check("映射不修改 result", result == result_snapshot, _brief(result))

    globals_before = {name: id(value) for name, value in vars(event_bridge).items()}
    for _ in range(3):
        tool_call_to_event("gen__acquire_item", {"item_name": "煤油灯"})
        tool_call_to_event("coc__check", {"skill": "侦查"})
        tool_call_to_event("unknown__tool", {})
        observe_tool_call(FakeBus(), "trunk__change_hp", {"delta": 1})
    globals_after = {name: id(value) for name, value in vars(event_bridge).items()}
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

    tree = ast.parse(BRIDGE_FILE.read_text(encoding="utf-8"))
    imported: list[str] = []
    opens: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == "open":
            opens.append(node.func.id)
    roots = {name.split(".")[0] for name in imported}
    check("源码只 import 标准库 + engine.event_schema",
          not (roots & {"coc", "main", "state_store"})
          and roots <= {"__future__", "json", "engine"},
          f"imports={sorted(imported)}")
    check("源码无 open / 文件 IO", not opens, f"opens={opens}")


# ============================================================
# 5. 事件日志字段
# ============================================================
def test_event_log_fields() -> None:
    print("-- 事件日志字段 --")

    check("trace 坐标固定为 event_runtime / event",
          TRACE_MODULE == "event_runtime" and TRACE_EVENT == "event",
          f"{TRACE_MODULE}/{TRACE_EVENT}")

    bus = FakeBus()
    event = observe_tool_call(bus, "trunk__change_hp", {"delta": -3})
    check("合法调用写恰好 1 条 trace", len(bus.records) == 1,
          _brief(bus.records))
    check("合法调用返回事件 dict", event == {"type": "change_hp", "delta": -3},
          _brief(event))

    record = bus.records[0] if bus.records else {}
    check("trace 三字段齐全",
          set(record) == {"module", "event", "detail"}
          and record.get("module") == "event_runtime"
          and record.get("event") == "event",
          _brief(record))
    try:
        payload = json.loads(record.get("detail") or "")
    except (TypeError, ValueError):
        payload = None
    check("detail 是合法 JSON 且字段恰为 tool/event",
          isinstance(payload, dict) and set(payload) == {"tool", "event"},
          _brief(payload))
    check("detail.tool 为工具名、detail.event 为已校验事件",
          isinstance(payload, dict)
          and payload.get("tool") == "trunk__change_hp"
          and payload.get("event") == {"type": "change_hp", "delta": -3},
          _brief(payload))

    bus2 = FakeBus()
    observe_tool_call(bus2, "coc__check", {"skill": "侦查", "difficulty": "困难"})
    payload2 = json.loads(bus2.records[0]["detail"]) if bus2.records else {}
    check("check_request 日志保留 skill/difficulty",
          payload2.get("event") == {"type": "check_request", "skill": "侦查",
                                    "difficulty": "困难"}, _brief(payload2))

    bus3 = FakeBus()
    observe_tool_call(bus3, "unknown__tool", {"x": 1})
    observe_tool_call(bus3, "trunk__change_hp", {"delta": 0})
    observe_tool_call(bus3, "trunk__change_hp", {"delta": "3"})
    observe_tool_call(bus3, "gen__acquire_item", None)
    check("未知工具 / 非法事件不写日志", bus3.records == [],
          _brief(bus3.records))

    bus4 = FakeBus()
    observe_tool_call(bus4, "trunk__change_hp", {"delta": 1})
    observe_tool_call(bus4, "gen__acquire_item", {"item_name": "铜钥匙"})
    check("多次合法调用按调用序逐条落日志",
          len(bus4.records) == 2
          and json.loads(bus4.records[0]["detail"])["tool"] == "trunk__change_hp"
          and json.loads(bus4.records[1]["detail"])["tool"] == "gen__acquire_item",
          _brief([json.loads(r["detail"])["tool"] for r in bus4.records]))

    event = observe_tool_call(BrokenBus(), "trunk__change_hp", {"delta": 1})
    check("trace 后端异常被吞，事件仍返回",
          event == {"type": "change_hp", "delta": 1}, _brief(event))
    check("bus 缺失不抛异常", observe_tool_call(None, "trunk__change_hp",
                                                 {"delta": 1}) is not None)

    bus5 = FakeBus()
    observe_tool_call(bus5, "gen__acquire_item", {"item_name": "铜钥匙"})
    check("中文事件值在 detail 中按原文出现",
          bus5.records and "铜钥匙" in bus5.records[0]["detail"],
          _brief(bus5.records))


# ============================================================
# 6. game_loop 接线（源码级）
# ============================================================
def test_game_loop_wiring() -> None:
    print("-- game_loop 接线 --")

    text = LOOP_FILE.read_text(encoding="utf-8")
    check("工具循环调用 _observe_event_runtime 恰好 1 次",
          text.count("_observe_event_runtime(self.bus, tc[\"name\"], "
                     "_tc_args, result)") == 1,
          f"count={text.count('_observe_event_runtime(self.bus')}")
    check("event_bridge 为 helper 内惰性 import（开关法：可整体退场）",
          "\nfrom engine.event_bridge" not in text
          and "from engine.event_bridge import observe_tool_call" in text,
          "top-level import found" if "\nfrom engine.event_bridge" in text else "")


def main() -> int:
    print("A4.4 工具调用 → 原语事件桥测试：")
    test_mapping_table()
    test_invalid_mappings()
    test_unknown_tools()
    test_stateless_and_purity()
    test_event_log_fields()
    test_game_loop_wiring()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
