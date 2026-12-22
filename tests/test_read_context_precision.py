# -*- coding: utf-8 -*-
"""读通道精确检索 gen__read_context 测试。

  1. npc_location 无 npc_id/name → needs_target；
  2. content 无 keyword/entity_id → needs_query（含 field=all）；
  3. foundation 无 keyword → needs_query；
  4. history 无 question → needs_query；
  5. pc_profile 保持当前 PC；
  6. 无目标不调用下游 handler、不返回数据；
  7. 有目标原样返回；
  8. 只读：调用前后状态快照一致；
 9. 菜单 14（第四批退役 gen__register_entity、两件与架构收口
     gen__note_location 退出后）。

运行：``python -X utf8 -B tests/test_read_context_precision.py``
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import ERROR_HINTS  # noqa: E402
from engine.llm_client import LLMClient  # noqa: E402
from coc import coc_mock  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _tool_names(tools: list[dict]) -> list[str]:
    return [str(((t or {}).get("function") or {}).get("name") or "")
            for t in tools]


def _ensure_type(state, name: str) -> None:
    try:
        state.register_type(name, 1, name)
    except Exception:  # noqa: BLE001 - 已注册即复用（测试夹具）
        pass


def _snapshot(state) -> str:
    return json.dumps(state.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


async def main() -> int:
    print("读通道精确检索 gen__read_context：")
    with tempfile.TemporaryDirectory(prefix="read-context-precision-") as tmp_saves:
        engine = build_coc_engine(
            llm=LLMClient(mock_backend=coc_mock.mock_stream,
                          error_hints=ERROR_HINTS),
            saves_dir=tmp_saves,
        )
        for cls in MODULE_CLASSES:
            mod = cls()
            mod.default_enabled = True
            engine.register_module(mod)
        engine.get_module("module_config_parser").load_config()

        menu = _tool_names(engine.kp_tools())
        check("KP 菜单 1（Phase7 后）", len(menu) == 1,
              f"menu={len(menu)} names={menu}")
        check("KP 菜单不含 gen__read_context（内部 handler 直调）",
              "gen__read_context" not in menu, f"menu={menu}")
        check("KP 菜单含 gen__query_state（唯一只读入口）",
              "gen__query_state" in menu, f"menu={menu}")

        stats = engine.rules.roll_stats()
        engine.new_game({
            "name": "林远", "age": 27, "gender": "男",
            "bg": "来查访叔父死因的记者",
            "attributes": stats["attributes"],
            "skills": {**engine.rules.cfg["skills"]["defaults"],
                       "侦查": 50, "聆听": 50},
        })
        state = engine.state

        # 夹具：NPC / 内容档案 / NPC 位置 / 实体条目（均为已登记客观状态）。
        _ensure_type(state, "extraction")
        _ensure_type(state, "npc_location")
        _ensure_type(state, "entity_entry")
        npc_id = state.create_entity(
            "npc", {"core": {"name": "老周", "brief": "码头看守"}},
            source="test")
        state.set_data("npc_location", "locations", {
            npc_id: {"npc_id": npc_id, "status": "nearby",
                     "last_known_place": "码头", "last_updated_round": 1},
        }, source="test")
        state.set_data("extraction", "contents", {
            "c1": {"content_id": "c1", "entity_id": npc_id,
                   "entity_name": "老周", "content_type": "clue",
                   "content_data": "密码是灯塔", "discovered_round": 1},
        }, source="test")
        state.set_data("entity_entry", npc_id, {"entries": [{
            "entry_id": f"{npc_id}_e1", "kind": "identity",
            "content": "老周是码头看守", "quote": "",
            "round": 1, "valid_from": 1, "valid_to": 0,
            "superseded_by": "",
        }]}, source="test")

        # 记录下游工具调用，验证无目标时 handler 不被调用。
        original_execute = engine.gateway.execute
        seen: list[str] = []

        async def recording_execute(name, arguments):
            seen.append(name)
            return await original_execute(name, arguments)

        engine.gateway.execute = recording_execute

        async def call(channel: str, **extra) -> dict:
            args = {"channel": channel}
            args.update(extra)
            return await engine.gateway.execute("gen__read_context", args)

        before = _snapshot(state)

        # ---- 无目标 / 无查询词：needs_*，不取数 ----
        seen.clear()
        npc_missing = await call("npc_location")
        content_missing = await call("content")
        content_all = await call("content", field="all")
        foundation_missing = await call("foundation")
        history_missing = await call("history")
        check("npc_location 无目标 → needs_target 且无数据",
              isinstance(npc_missing, dict)
              and npc_missing.get("needs_target") is True
              and "error" not in npc_missing
              and not any(k in npc_missing for k in
                          ("npc_id", "name", "status",
                           "last_known_place", "locations")),
              str(npc_missing)[:200])
        check("content 无查询词 → needs_query 且无数据",
              isinstance(content_missing, dict)
              and content_missing.get("needs_query") is True
              and "error" not in content_missing
              and not any(k in content_missing for k in ("contents", "count")),
              str(content_missing)[:200])
        check("content field=all 不返回全量 → needs_query",
              isinstance(content_all, dict)
              and content_all.get("needs_query") is True
              and "contents" not in content_all,
              str(content_all)[:200])
        check("foundation 无 keyword → needs_query 且无数据",
              isinstance(foundation_missing, dict)
              and foundation_missing.get("needs_query") is True
              and "error" not in foundation_missing
              and not any(k in foundation_missing for k in ("hits", "count")),
              str(foundation_missing)[:200])
        check("history 无 question → needs_query 且无数据",
              isinstance(history_missing, dict)
              and history_missing.get("needs_query") is True
              and "error" not in history_missing
              and not any(k in history_missing for k in
                          ("records", "history", "count")),
              str(history_missing)[:200])
        check("无目标不调用下游 query handler",
              seen == ["gen__read_context"] * 5, f"seen={seen}")

        engine.gateway.execute = original_execute

        # ---- pc_profile 保持当前 PC（不返回 NPC） ----
        pc = await call("pc_profile")
        check("pc_profile 保持当前 PC 且返回背景",
              isinstance(pc, dict) and "error" not in pc
              and pc.get("bg") == "来查访叔父死因的记者",
              str(pc)[:200])

        # ---- 有目标原样返回 ----
        foundation = await call("foundation", key="灯塔")
        check("foundation 有 keyword 正常返回",
              isinstance(foundation, dict) and "error" not in foundation
              and int(foundation.get("count", 0)) >= 1
              and "hits" in foundation, str(foundation)[:200])

        content = await call("content", key="密码")
        check("content 有 keyword 正常返回",
              isinstance(content, dict) and "error" not in content
              and int(content.get("count", 0)) >= 1
              and "contents" in content, str(content)[:200])

        content_entity = await call("content", entity_id=npc_id)
        check("content 有 entity_id 正常返回",
              isinstance(content_entity, dict)
              and "error" not in content_entity
              and int(content_entity.get("count", 0)) >= 1
              and "contents" in content_entity,
              str(content_entity)[:200])

        npc_loc = await call("npc_location", key="老周")
        check("npc_location 有目标正常返回",
              isinstance(npc_loc, dict) and "error" not in npc_loc
              and npc_loc.get("name") == "老周"
              and npc_loc.get("status") == "nearby",
              str(npc_loc)[:200])

        npc_loc_id = await call("npc_location", field="npc_id", key=npc_id)
        check("npc_location 按 npc_id 正常返回",
              isinstance(npc_loc_id, dict) and "error" not in npc_loc_id
              and npc_loc_id.get("name") == "老周",
              str(npc_loc_id)[:200])

        history = await call("history", key="老周")
        check("history 有 question 正常返回",
              isinstance(history, dict) and "error" not in history
              and int(history.get("count", 0)) >= 1
              and "records" in history, str(history)[:200])

        after = _snapshot(state)
        check("只读：全部调用前后状态快照一致", before == after,
              "state mutated")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
