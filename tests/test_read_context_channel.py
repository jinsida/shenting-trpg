# -*- coding: utf-8 -*-
"""只读上下文通道 gen__read_context（内部 handler）测试。

  1. 5 个 channel 都返回：pc_profile / foundation / content /
     npc_location / history；
  2. 无效 channel → error；
  3. 只读：调用前后状态快照一致，不写状态、不调写路径；
 4.：gen__read_context 退出 KP 菜单（handler/注册表保留，本测试直调网关），
 KP 唯一只读入口为 gen__query_state；架构收口第一切片
     gen__note_location 退出后菜单 14 件；旧 4 个 query 不恢复；
  5. 全量（由外层全量回归承载）。

运行：``python -X utf8 -B tests/test_read_context_channel.py``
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
OLD_QUERIES = (
    "gen__query_foundation",
    "gen__query_content",
    "gen__query_pc_profile",
    "gen__query_npc_location",
)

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
    print("只读上下文通道 gen__read_context：")
    with tempfile.TemporaryDirectory(prefix="read-context-") as tmp_saves:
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
        check("KP 菜单 1（Phase7 后只留 gen__query_state）",
              len(menu) == 1, f"menu={len(menu)} names={menu}")
        check("KP 菜单不含 gen__note_location（后台地点流水线接管）",
              "gen__note_location" not in menu, f"menu={menu}")
        check("KP 菜单不含 gen__read_context（内部 handler 保留，直调网关）",
              "gen__read_context" not in menu, f"menu={menu}")
        check("KP 菜单含唯一只读入口 gen__query_state",
              "gen__query_state" in menu, f"menu={menu}")
        check("旧 4 个 query 工具不恢复（不在菜单）",
              all(n not in menu for n in OLD_QUERIES),
              f"present={[n for n in OLD_QUERIES if n in menu]}")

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

        async def call(channel: str, **extra) -> dict:
            return await engine.gateway.execute(
                "gen__read_context", {"channel": channel, **extra})

        pc = await call("pc_profile")
        check("channel=pc_profile 返回角色卡背景",
              isinstance(pc, dict) and "error" not in pc
              and pc.get("bg") == "来查访叔父死因的记者",
              str(pc)[:200])

        foundation = await call("foundation", key="灯塔")
        check("channel=foundation 返回世界记忆检索结果",
              isinstance(foundation, dict) and "error" not in foundation
              and int(foundation.get("count", 0)) >= 1
              and "hits" in foundation,
              str(foundation)[:200])

        content = await call("content", key="密码")
        check("channel=content 返回内容档案命中",
              isinstance(content, dict) and "error" not in content
              and int(content.get("count", 0)) >= 1
              and "contents" in content,
              str(content)[:200])

        npc_loc = await call("npc_location", key="老周")
        check("channel=npc_location 返回 NPC 位置",
              isinstance(npc_loc, dict) and "error" not in npc_loc
              and npc_loc.get("name") == "老周"
              and npc_loc.get("status") == "nearby",
              str(npc_loc)[:200])

        history = await call("history", key="老周")
        check("channel=history 返回历史记录",
              isinstance(history, dict) and "error" not in history
              and int(history.get("count", 0)) >= 1
              and "records" in history,
              str(history)[:200])

        bad = await call("not_a_channel")
        check("无效 channel 返回 error",
              isinstance(bad, dict) and "error" in bad,
              str(bad)[:200])

        before = _snapshot(state)
        results = {
            "pc_profile": await call("pc_profile"),
            "foundation": await call("foundation", key="灯塔"),
            "content": await call("content", key="密码"),
            "npc_location": await call("npc_location", key="老周"),
            "history": await call("history", key="老周"),
        }
        after = _snapshot(state)
        check("只读：5 通道调用前后状态快照一致", before == after,
              "state mutated")
        check("只读：5 通道均不返回写错误/无异常",
              all(isinstance(results[c], dict) and "error" not in results[c]
                  for c in CHANNELS),
              str({c: results[c].get("error") for c in CHANNELS
                   if results[c].get("error")})[:200])

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
