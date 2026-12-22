# -*- coding: utf-8 -*-
"""册子索引 gen__read_context 测试。

  1. 不带 channel → {index:[{channel,description}...]}；
  2. 带 channel → 既有查询数据（5 个通道）；
  3. 索引 5 项、描述 10-20 字；
  4. 无效 channel → error；
  5. 只读：索引与通道调用前后状态快照一致；
 6. 菜单 14（第四批退役 gen__register_entity、两件与架构收口
     gen__note_location 退出后）。

运行：``python -X utf8 -B tests/test_read_context_index.py``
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

CHANNELS = ("pc_profile", "foundation", "content", "npc_location", "history")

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


def _tool_schema(tools: list[dict], name: str) -> dict:
    for t in tools:
        fn = (t or {}).get("function") or {}
        if fn.get("name") == name:
            return fn.get("parameters") or {}
    return {}


def _ensure_type(state, name: str) -> None:
    try:
        state.register_type(name, 1, name)
    except Exception:  # noqa: BLE001 - 已注册即复用（测试夹具）
        pass


def _snapshot(state) -> str:
    return json.dumps(state.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


async def main() -> int:
    print("册子索引 gen__read_context：")
    with tempfile.TemporaryDirectory(prefix="read-context-index-") as tmp_saves:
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
        schema = _tool_schema(engine.kp_tools(), "gen__query_state")
        check("mode 可选（必填列表不含 mode）",
              "mode" not in list(schema.get("required") or []),
              str(schema)[:200])
        mode_enum = list(((schema.get("properties") or {}).get("mode") or {})
                         .get("enum") or [])
        check("mode 枚举含四状态模式 + 五册子通道",
              all(m in mode_enum for m in CHANNELS)
              and all(m in mode_enum for m in
                      ("holding", "placement", "entity", "condition")),
              f"enum={mode_enum}")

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

        async def call(**args) -> dict:
            return await engine.gateway.execute("gen__read_context", args)

        # 1. 不带 channel → 索引。
        before = _snapshot(state)
        index = await call()
        index_channels = [row.get("channel") for row in index.get("index", [])]
        check("无 channel 返回 index",
              isinstance(index, dict) and "index" in index
              and "error" not in index, str(index)[:200])
        check("索引 5 项且通道齐全",
              index_channels == list(CHANNELS),
              f"channels={index_channels}")
        rows = index.get("index", [])
        check("索引每项含 channel/description",
              all(isinstance(r, dict) and isinstance(r.get("channel"), str)
                  and isinstance(r.get("description"), str) for r in rows),
              str(rows)[:200])
        bad_len = {r.get("channel"): len(r.get("description", ""))
                   for r in rows
                   if not (10 <= len(r.get("description", "")) <= 20)}
        check("索引描述 10-20 字",
              bool(rows) and not bad_len, f"bad={bad_len}")

        # 2. 带 channel → 既有查询数据。
        pc = await call(channel="pc_profile")
        check("channel=pc_profile 返回角色卡背景",
              isinstance(pc, dict) and "error" not in pc
              and pc.get("bg") == "来查访叔父死因的记者",
              str(pc)[:200])

        foundation = await call(channel="foundation", key="灯塔")
        check("channel=foundation 返回世界记忆检索结果",
              isinstance(foundation, dict) and "error" not in foundation
              and int(foundation.get("count", 0)) >= 1
              and "hits" in foundation, str(foundation)[:200])

        content = await call(channel="content", key="密码")
        check("channel=content 返回内容档案命中",
              isinstance(content, dict) and "error" not in content
              and int(content.get("count", 0)) >= 1
              and "contents" in content, str(content)[:200])

        npc_loc = await call(channel="npc_location", key="老周")
        check("channel=npc_location 返回 NPC 位置",
              isinstance(npc_loc, dict) and "error" not in npc_loc
              and npc_loc.get("name") == "老周"
              and npc_loc.get("status") == "nearby", str(npc_loc)[:200])

        history = await call(channel="history", key="老周")
        check("channel=history 返回历史记录",
              isinstance(history, dict) and "error" not in history
              and int(history.get("count", 0)) >= 1
              and "records" in history, str(history)[:200])

        # 3. 无效 channel → error。
        bad = await call(channel="not_a_channel")
        check("无效 channel 返回 error",
              isinstance(bad, dict) and "error" in bad, str(bad)[:200])

        # 4. 只读。
        index_again = await call()
        channels_calls = {
            "pc_profile": await call(channel="pc_profile"),
            "foundation": await call(channel="foundation", key="灯塔"),
            "content": await call(channel="content", key="密码"),
            "npc_location": await call(channel="npc_location", key="老周"),
            "history": await call(channel="history", key="老周"),
        }
        after = _snapshot(state)
        check("只读：索引与 5 通道调用前后状态快照一致",
              before == after, "state mutated")
        check("只读：索引与 5 通道均无写错误",
              isinstance(index_again, dict) and "index" in index_again
              and all(isinstance(channels_calls[c], dict)
                      and "error" not in channels_calls[c]
                      for c in CHANNELS),
              str({c: channels_calls[c].get("error") for c in CHANNELS
                   if channels_calls[c].get("error")})[:200])

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
