# -*- coding: utf-8 -*-
"""统一延迟效果重放（ToolGateway deferred effect）


覆盖：
  1. 可延迟失败 reason 在集合内 → 入队 → entity_scan 更新后重放成功一次；
  2. 重放仍失败 → 不入队、不循环（再调重放 attempted=0）；
  3. 非可延迟 reason → 不入队；
  4. 重放期间不重复入队（重放再失败也不回到队列）；
  5. 仅 ENTITY_SCAN 开态排队（关态不入队）；
  6. 旧 add_possession 专用队列/函数/入队分支已删除，add_possession 仍保持
     正常拒绝语义（item_not_registered / item_not_in_scene 零写入）。

运行：``python -X utf8 -B tests/test_deferred_effect_replay.py``
只用内存 StateStore；不联网、不写日志/存档/__pycache__、不碰端口。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定
    pass

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from coc import entity_scan  # noqa: E402
from coc import trunk_tools  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


class _FakeLLM:
    """只实现 entity_scan 判定调用用到的 stream_chat。"""

    def __init__(self, payload: dict) -> None:
        self.payload = payload

    async def stream_chat(self, messages, tools=None, **_kwargs):
        yield {"type": "delta",
               "text": json.dumps(self.payload, ensure_ascii=False)}


def _new_state(round_no: int = 1):
    state = StateStore()
    state.set_round(round_no)
    state.register_type("clock", 1, "测试用 clock")
    state.register_type("extraction", 1, "测试用 extraction")
    pc_id = state.create_entity(
        "pc", {"core": {"name": "调查员", "hp": 10, "hp_max": 10}},
        source="test", round_no=round_no)
    place_id = state.create_entity(
        "place", {"core": {"name": "厨房"}}, source="test", round_no=round_no)
    entity_scan.set_scene_active(state, place_id, round_no)
    return state, pc_id, place_id


def _mention_item(text: str) -> dict:
    return {"text": text, "kind": "item", "alias_of": "",
            "importance": "minor", "parent_text": "", "slot": "",
            "identity_slot": "", "slot_evidence": ""}


def _find_item(state, name: str):
    for ent in state.list_entities(only_world=False):
        if ((ent.get("data") or {}).get("core") or {}).get("name") == name:
            return ent
    return None


def _tool_schema():
    return {
        "type": "object", "required": ["name"],
        "properties": {
            "name": {"type": "string"},
            "reason": {"type": "string"},
        },
    }


async def _execute(gateway: ToolGateway, name: str, args: dict) -> dict:
    return await gateway.execute(name, args)


async def _scan(state, payload: dict, *, text: str, round_no: int = 1,
                gateway=None) -> dict:
    scanner = entity_scan.EntityMentionScanner(llm=_FakeLLM(payload))
    return await scanner.scan_and_apply(state, text, round_no,
                                        player_input="", bus=None,
                                        gateway=gateway)


def _run(coro):
    return asyncio.run(coro)


def main() -> int:
    print("统一延迟效果重放（ToolGateway deferred effect）：")
    old_enabled = getattr(config, "ENTITY_SCAN_ENABLED", None)
    try:
        # ------------------------------------------------------------
        # 1) 可延迟失败入队 → entity_scan 更新后重放成功一次
        # ------------------------------------------------------------
        print("\n[1] 可延迟失败入队 → entity_scan 创建 item 后重放成功一次")
        config.ENTITY_SCAN_ENABLED = True
        state, _pc_id, _place = _new_state(round_no=1)
        gateway = ToolGateway()
        calls: list[dict] = []
        successes: list[dict] = []

        def pick_knife(args: dict) -> dict:
            calls.append(dict(args))
            if _find_item(state, "菜刀") is None:
                return {"error": "未登记", "status": "rejected",
                        "reason": "item_not_registered"}
            successes.append(dict(args))
            return {"ok": True, "item": "菜刀"}

        gateway.register_tool("coc__pick_knife", "测试工具", _tool_schema(),
                              pick_knife, source="coc")
        res = _run(_execute(gateway, "coc__pick_knife",
                            {"name": "菜刀", "reason": "我把菜刀拿在手里。"}))
        check("首次执行：rejected / item_not_registered",
              res.get("status") == "rejected"
              and res.get("reason") == "item_not_registered", repr(res))
        check("首次失败只执行一次（此时未重放）",
              len(calls) == 1 and len(successes) == 0,
              f"calls={calls!r}")
        report = _run(_scan(
            state, {"mentions": [_mention_item("菜刀")]},
            text="我把菜刀拿在手里。", round_no=1, gateway=gateway))
        rep = report.get("deferred_replay") or {}
        check("entity_scan 创建 item",
              _find_item(state, "菜刀") is not None, repr(_find_item(state, "菜刀")))
        check("报告 deferred_replay：attempted=1 / succeeded=1 / failed=0",
              rep.get("attempted") == 1 and rep.get("succeeded") == 1
              and rep.get("failed") == 0, repr(rep))
        rows = rep.get("results") or []
        row = rows[0] if rows else {}
        check("报告记录工具名 + 参数",
              row.get("tool") == "coc__pick_knife"
              and (row.get("args") or {}).get("name") == "菜刀"
              and (row.get("args") or {}).get("reason") == "我把菜刀拿在手里。",
              repr(row))
        check("重放成功一次：handler 共 2 次、成功 1 次",
              len(calls) == 2 and len(successes) == 1
              and row.get("ok") is True,
              f"calls={len(calls)} successes={len(successes)}")
        again = _run(gateway.replay_deferred())
        check("同一轮再调重放：attempted=0（不重复重放）",
              again.get("attempted") == 0
              and len(calls) == 2 and len(successes) == 1, repr(again))
        saved = state.get_data("entity_scan", "last", {}) or {}
        check("报告已落 state（last 含 deferred_replay）",
              (saved.get("deferred_replay") or {}).get("succeeded") == 1,
              repr(saved.get("deferred_replay")))

        # ------------------------------------------------------------
        # 2) 重放仍失败 → 不入队、不循环
        # ------------------------------------------------------------
        print("\n[2] 重放仍失败：不入队、不循环")
        state2, _pc2, _place2 = _new_state(round_no=1)
        gateway2 = ToolGateway()
        calls2: list[dict] = []

        def always_missing(args: dict) -> dict:
            calls2.append(dict(args))
            return {"error": "未登记", "status": "rejected",
                    "reason": "item_not_registered"}

        gateway2.register_tool("coc__always_missing", "测试工具", _tool_schema(),
                               always_missing, source="coc")
        res2 = _run(_execute(gateway2, "coc__always_missing", {"name": "手电筒"}))
        check("首次失败：rejected / item_not_registered",
              res2.get("reason") == "item_not_registered", repr(res2))
        report2 = _run(_scan(
            state2, {"mentions": []}, text="桌上没有手电筒。",
            round_no=1, gateway=gateway2))
        rep2 = report2.get("deferred_replay") or {}
        check("重放仍失败：attempted=1 / failed=1 / succeeded=0",
              rep2.get("attempted") == 1 and rep2.get("failed") == 1
              and rep2.get("succeeded") == 0, repr(rep2))
        check("重放失败原因仍是 item_not_registered",
              ((rep2.get("results") or [{}])[0].get("result") or {}).get("reason")
              == "item_not_registered", repr(rep2))
        again2 = _run(gateway2.replay_deferred())
        check("失败后队列为空：再调重放 attempted=0、不再执行 handler",
              again2.get("attempted") == 0 and len(calls2) == 2,
              f"again={again2!r} calls={len(calls2)}")
        check("仍无 item、未新建实体",
              _find_item(state2, "手电筒") is None
              and len(state2.list_entities(only_world=False)) == 2)

        # ------------------------------------------------------------
        # 3) 非可延迟 reason → 不入队
        # ------------------------------------------------------------
        print("\n[3] 非可延迟 reason 不入队")
        gateway3 = ToolGateway()
        calls3: list[dict] = []

        def other_reject(args: dict) -> dict:
            calls3.append(dict(args))
            return {"error": "别的拒绝", "status": "rejected",
                    "reason": "some_other_reason"}

        gateway3.register_tool("coc__other_reject", "测试工具", _tool_schema(),
                               other_reject, source="coc")
        res3 = _run(_execute(gateway3, "coc__other_reject", {"name": "钥匙"}))
        rep3 = _run(gateway3.replay_deferred())
        check("非可延迟 reason 仍按原样拒绝",
              res3.get("reason") == "some_other_reason", repr(res3))
        check("非可延迟 reason 不入队：attempted=0、handler 仅 1 次",
              rep3.get("attempted") == 0 and len(calls3) == 1, repr(rep3))

        # ------------------------------------------------------------
        # 4) 重放期间不重复入队（重放失败不回到队列）
        # ------------------------------------------------------------
        print("\n[4] 重放期间不重复入队")
        state4, _pc4, _place4 = _new_state(round_no=1)
        gateway4 = ToolGateway()
        calls4: list[dict] = []

        def fail_then_scene_fail(args: dict) -> dict:
            calls4.append(dict(args))
            if len(calls4) == 1:
                return {"error": "未登记", "status": "rejected",
                        "reason": "item_not_registered"}
            return {"error": "不在场景", "status": "rejected",
                    "reason": "item_not_in_scene"}

        gateway4.register_tool("coc__fail_then_scene_fail", "测试工具",
                               _tool_schema(), fail_then_scene_fail, source="coc")
        res4 = _run(_execute(gateway4, "coc__fail_then_scene_fail",
                             {"name": "煤油灯"}))
        check("首次失败 item_not_registered 入队",
              res4.get("reason") == "item_not_registered", repr(res4))
        report4 = _run(_scan(
            state4, {"mentions": []}, text="我没有碰煤油灯。",
            round_no=1, gateway=gateway4))
        rep4 = report4.get("deferred_replay") or {}
        check("重放执行一次：attempted=1 / failed=1",
              rep4.get("attempted") == 1 and rep4.get("failed") == 1,
              repr(rep4))
        check("重放返回的失败 reason=item_not_in_scene（可延迟但不入队）",
              ((rep4.get("results") or [{}])[0].get("result") or {}).get("reason")
              == "item_not_in_scene", repr(rep4))
        again4 = _run(gateway4.replay_deferred())
        check("重放期间未重复入队：再调重放 attempted=0、handler 仅 2 次",
              again4.get("attempted") == 0 and len(calls4) == 2,
              f"again={again4!r} calls={len(calls4)}")

        # ------------------------------------------------------------
        # 5) 仅 ENTITY_SCAN 开态排队（关态不入队）
        # ------------------------------------------------------------
        print("\n[5] ENTITY_SCAN 关态不排队")
        config.ENTITY_SCAN_ENABLED = False
        state5, _pc5, _place5 = _new_state(round_no=1)
        gateway5 = ToolGateway()
        calls5: list[dict] = []

        def off_reject(args: dict) -> dict:
            calls5.append(dict(args))
            return {"error": "未登记", "status": "rejected",
                    "reason": "item_not_registered"}

        gateway5.register_tool("coc__off_reject", "测试工具", _tool_schema(),
                               off_reject, source="coc")
        res5 = _run(_execute(gateway5, "coc__off_reject", {"name": "钥匙"}))
        rep5 = _run(gateway5.replay_deferred())
        check("关态失败仍正常拒绝",
              res5.get("status") == "rejected"
              and res5.get("reason") == "item_not_registered", repr(res5))
        check("关态不入队：attempted=0、handler 仅 1 次",
              rep5.get("attempted") == 0 and len(calls5) == 1, repr(rep5))
        config.ENTITY_SCAN_ENABLED = True

        # ------------------------------------------------------------
        # 6) 旧 add_possession 专用队列/函数已删除；拒绝语义保持
        # ------------------------------------------------------------
        print("\n[6] 旧 add_possession 专用重试已删除；正常拒绝语义保持")
        for old_name in ("_PENDING_ADD_POSSESSIONS",
                         "queue_add_possession_retry",
                         "pending_add_possessions",
                         "retry_pending_add_possessions"):
            check(f"已删除 {old_name}", not hasattr(trunk_tools, old_name))
        check("entity_scan 已删除专用重试函数",
              not hasattr(entity_scan, "_retry_queued_add_possessions"))
        state6, _pc6, _place6 = _new_state(round_no=2)
        res6 = trunk_tools.add_possession(
            state6, {"name": "手电筒", "reason": "我拿起手电筒。"})
        check("add_possession 仍拒绝 item_not_registered、零写入",
              res6.get("status") == "rejected"
              and res6.get("reason") == "item_not_registered"
              and _find_item(state6, "手电筒") is None
              and len(state6.list_entities(only_world=False)) == 2,
              repr(res6))
    finally:
        if old_enabled is None:
            try:
                delattr(config, "ENTITY_SCAN_ENABLED")
            except AttributeError:
                pass
        else:
            config.ENTITY_SCAN_ENABLED = old_enabled

    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n统一延迟效果重放 · {passed}/{total} 通过")
    if passed != total:
        for n, ok, d in RESULTS:
            if not ok:
                print(f"  FAIL: {n} | {d}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
