# -*- coding: utf-8 -*-
"""KP 物品工具入口统一测试。


覆盖：
  1. KP 生成菜单不含 gen__register_entity / trunk__add_possession /
     gen__acquire_item / gen__read_context，含唯一只读入口 gen__query_state；
  2. 注册表/gateway 直调保留 gen__register_entity / trunk__add_possession /
     gen__acquire_item / gen__read_context；
  3. 后台 entity_scan 仍可登记新实体（source=entity_scan）；
  4. 程序内部直调 gen__register_entity → gen__acquire_item 获取路径不破；
  5. KP 面向提示不再要求调用 gen__acquire_item / gen__read_context，
     提取协议/硬性提取不含 gen__register_entity。

运行：``python -X utf8 -B tests/test_kp_tool_menu_single_item_entry.py``
只用 StateStore + 最小 ModuleContext；引擎菜单用 Mock LLM + 临时存档目录，
不联网、不复用存档、不写目标树产物。
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402

try:
    config.TUNABLE.setdefault("observability", {})["enabled"] = False
except Exception:      # noqa: BLE001 - 关不掉也不影响判定
    pass

from config import ERROR_HINTS  # noqa: E402
from engine.llm_client import LLMClient  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc import coc_mock  # noqa: E402
from coc import entity_scan  # noqa: E402
import coc.structured_extraction as structured_extraction  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


def brief(value, limit: int = 300) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


class _FakeBus:
    round_no = 1
    current_module = None

    def __init__(self) -> None:
        self.records: list[dict] = []

    def is_enabled(self, module_name: str) -> bool:
        return True

    def trace(self, module: str, event: str, detail: str = "") -> None:
        self.records.append({"module": module, "event": event, "detail": detail})

    def add_constraint(self, **_kwargs) -> None:
        return None


class _FakeAssembler:
    def inject(self, *_args, **_kwargs) -> None:
        return None


class _FakeLLM:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload, ensure_ascii=False)

    async def stream_chat(self, messages, tools=None, **_kwargs):
        yield {"type": "delta", "text": self._raw}


class _CollectAI:
    def __init__(self) -> None:
        self.hidden: list[dict] = []
        self.contexts: list[dict] = []
        self.tools: dict[str, dict] = {}

    def inject_hidden_instruction(self, text, priority=0, **kwargs) -> None:
        self.hidden.append({"text": str(text), "priority": priority, **kwargs})

    def inject_context(self, layer, content, priority=0, **kwargs) -> None:
        self.contexts.append({"layer": layer, "content": str(content),
                              "priority": priority, **kwargs})

    def register_tool(self, **kwargs) -> None:
        self.tools[kwargs["name"]] = kwargs


def _tool_names(tools: list[dict]) -> list[str]:
    return [str(((t or {}).get("function") or {}).get("name") or "")
            for t in tools]


# ============================================================
# 1. KP 菜单 / 网关注册表
# ============================================================
def test_menu_and_gateway() -> None:
    print("-- 1. KP 菜单与网关直调保留 --")
    with tempfile.TemporaryDirectory(prefix="kp-menu-entry-") as tmp_saves:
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
        gw = _tool_names(engine.gateway.openai_tools())
        check("KP 菜单不含 gen__register_entity",
              "gen__register_entity" not in menu, f"menu={menu}")
        check("KP 菜单不含 trunk__add_possession",
              "trunk__add_possession" not in menu, f"menu={menu}")
        check("KP 菜单不含 gen__acquire_item（退出 KP 常规回调；内部保留）",
              "gen__acquire_item" not in menu, f"menu={menu}")
        check("KP 菜单不含 gen__read_context（内部 handler 保留）",
              "gen__read_context" not in menu, f"menu={menu}")
        check("KP 菜单含唯一只读入口 gen__query_state",
              "gen__query_state" in menu, f"menu={menu}")
        check("KP 菜单不含 gen__register_content / gen__register_clue（Phase6 后台化）",
              "gen__register_content" not in menu and "gen__register_clue" not in menu,
              f"menu={menu}")
        check("网关注册表仍含 gen__register_entity（程序直调保留）",
              "gen__register_entity" in gw
              and engine.gateway.has_tool("gen__register_entity"),
              f"gw={gw}")
        check("网关注册表仍含 trunk__add_possession（程序直调保留）",
              "trunk__add_possession" in gw
              and engine.gateway.has_tool("trunk__add_possession"),
              f"gw={gw}")
        check("网关注册表仍含 gen__acquire_item / gen__read_context（内部保留）",
              all(engine.gateway.has_tool(n) for n in
                  ("gen__acquire_item", "gen__read_context")),
              f"gw={gw}")


# ============================================================
# 2. 程序直调：register_entity → acquire_item
# ============================================================
def _make_store() -> tuple[StateStore, str]:
    state = StateStore()
    state.set_round(1)
    state.register_type("clock", 1, "测试用 clock")
    pc_id = state.create_entity(
        "pc", {"core": {"name": "林远", "hp": 10, "hp_max": 12}},
        source="test")
    return state, pc_id


def _add_place(state: StateStore, name: str) -> str:
    return state.create_entity("place", {"core": {"name": name}}, source="test")


def _seed_temp(state: StateStore, name: str) -> None:
    temp = list(state.get_data("extraction", "temp", []) or [])
    temp.append({"id": f"temp_{len(temp) + 1}", "round": 0,
                 "kind": "note_temp", "text": name})
    state.set_data("extraction", "temp", temp, source="test")


def _extraction_gateway(state: StateStore):
    gateway = ToolGateway()
    module = structured_extraction.StructuredExtraction()
    state_access.register_module_writes(module.name, module.writes)
    bus = _FakeBus()
    ctx = ModuleContext(
        state, AIPrimitives(bus, gateway, _FakeAssembler(), module.name),
        bus, "kp-entry-test", 0)
    module.on_register(ctx)
    return gateway


def _execute(gateway: ToolGateway, tool: str, args: dict) -> dict:
    async def _go():
        round_scope.set_text("")
        try:
            with state_access.writer_scope(gateway.writer_of(tool)):
                return await gateway.execute(tool, args)
        finally:
            round_scope.clear()
    return asyncio.run(_go())


def test_direct_register_and_acquire() -> None:
    print("-- 2. 程序直调 register_entity → acquire_item --")
    state, pc_id = _make_store()
    scene = _add_place(state, "六号房")
    entity_scan.set_scene_active(state, scene, 1)
    gateway = _extraction_gateway(state)

    _seed_temp(state, "铜牌")
    reg = _execute(gateway, "gen__register_entity",
                   {"etype": "item", "name": "铜牌", "brief": "铜牌（测试）",
                    "scope": "world"})
    item_id = str(reg.get("entity_id") or "")
    check("gen__register_entity 网关直调仍可登记",
          reg.get("registered") is True and reg.get("status") == "registered"
          and item_id.startswith("item_"), brief(reg))
    check("gen__acquire_item 仍在网关注册表",
          gateway.has_tool("gen__acquire_item"),
          f"has_tool={gateway.has_tool('gen__acquire_item')}")
    acq = _execute(gateway, "gen__acquire_item",
                   {"item_name": "铜牌", "source": "pickup"})
    pc_ent = state.get_entity(pc_id) or {}
    poss = list((((pc_ent.get("data") or {}).get("core") or {})
                 .get("possessions") or []))
    check("gen__acquire_item 获取路径仍工作（入栏）",
          acq.get("allowed") is True
          and acq.get("status") == "registered"
          and item_id in poss,
          brief({"acquire": acq, "possessions": poss}))


# ============================================================
# 3. 后台扫描登记
# ============================================================
def test_background_scan_registers_entity() -> None:
    print("-- 3. 后台 entity_scan 仍可登记 --")
    check("ENTITY_SCAN_ENABLED 缺省为真",
          bool(getattr(config, "ENTITY_SCAN_ENABLED", False)) is True,
          f"ENTITY_SCAN_ENABLED={getattr(config, 'ENTITY_SCAN_ENABLED', None)}")
    state = StateStore()
    state.set_round(3)
    state.register_type("extraction", 1, "测试用 extraction")
    scanner = entity_scan.EntityMentionScanner(
        llm=_FakeLLM({"mentions": [
            {"text": "灯塔守卫", "kind": "person", "importance": "minor"}]}))
    rep = asyncio.run(scanner.scan_and_apply(
        state, "灯塔守卫站在门口，看着你。", round_no=3,
        known=[], player_input="", bus=None))
    hits = [e for e in state.list_entities(only_world=False)
            if e.get("type") == "npc"
            and (((e.get("data") or {}).get("core") or {})
                 .get("name") == "灯塔守卫")]
    created = [c for c in (rep.get("created") or [])
               if c.get("name") == "灯塔守卫"]
    audit = state.audit_tail(200)
    src_audit = [a for a in audit
                 if a.get("op") == "create_entity"
                 and a.get("type") == "npc"
                 and a.get("source") == entity_scan.MODULE_NAME]
    check("后台扫描创建 npc 实体（实体表命中）",
          len(hits) == 1, brief({"hits": hits, "created": created}))
    check("后台扫描报告 created 含该实体",
          len(created) == 1 and created[0].get("type") == "npc",
          brief(rep.get("created")))
    check("后台创建审计 source=entity_scan",
          len(src_audit) >= 1, brief(src_audit))
    check("后台登记未依赖 gen__register_entity 工具调用",
          "gen__register_entity" not in json.dumps(rep, ensure_ascii=False),
          brief(rep)[:200])


# ============================================================
# 4. KP 提示：后台登记语义 + 唯一获取 callback
# ============================================================
def test_kp_prompts_background_semantics() -> None:
    print("-- 4. KP 提示语义 --")
    for fname in ("kp_general.txt", "kp_general_recheck.txt"):
        prompt = (ROOT / "prompts" / fname).read_text(encoding="utf-8")
        check(f"{fname} 不含 gen__register_entity 硬性调用",
              "gen__register_entity" not in prompt,
              f"count={prompt.count('gen__register_entity')}")
        check(f"{fname} 不再承载工具调用/后台登记操作说明",
              "【工具调用】" not in prompt
              and "gen__query_state" not in prompt
              and "后台会自动登记" not in prompt,
              "static still carries tool/background manual")
        check(f"{fname} 不再要求 KP 调 gen__acquire_item / gen__read_context",
              "gen__acquire_item" not in prompt
              and "gen__read_context" not in prompt,
              f"acquire={prompt.count('gen__acquire_item')} "
              f"read_context={prompt.count('gen__read_context')}")

    state = StateStore()
    state.set_round(1)
    state.register_type("extraction", 1, "测试用 extraction")
    ai = _CollectAI()
    ctx = SimpleNamespace(state=state, ai=ai, bus=_FakeBus(), round_no=1)
    module = structured_extraction.StructuredExtraction()
    module.on_player_input(ctx, "我到达灯塔，捡起铜钥匙，记下密码")
    hidden = "\n".join(item["text"] for item in ai.hidden)
    check("提取协议不再要求获得物品调用 gen__acquire_item",
          all("gen__acquire_item" not in i["text"] for i in ai.hidden),
          hidden[:300])
    check("提取协议改为后台记录可追踪内容（不再要求 gen__register_content）",
          any("【提取协议】" in t and "可追踪内容在叙事中写清即可" in t
              for t in (i["text"] for i in ai.hidden))
          and all("gen__register_content" not in i["text"] for i in ai.hidden),
          hidden[:300])
    check("提取协议不再要求调用 gen__register_entity",
          all("gen__register_entity" not in i["text"] for i in ai.hidden),
          hidden[:300])
    check("提取协议/移动提示写明后台自动登记",
          any("后台会自动登记" in i["text"] for i in ai.hidden)
          and any("玩家正在移动" in i["text"]
                  and "后台自动登记" in i["text"] for i in ai.hidden),
          hidden[:400])
    check("硬性获取提示不再注入 gen__acquire_item 调用要求",
          all("gen__acquire_item" not in i["text"] for i in ai.hidden),
          hidden[:300])


def main() -> int:
    print("KP 物品工具入口统一：")
    test_menu_and_gateway()
    test_direct_register_and_acquire()
    test_background_scan_registers_entity()
    test_kp_prompts_background_semantics()
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    total = len(RESULTS)
    print(f"\nKP 物品工具入口统一 · {passed}/{total} 通过")
    if passed != total:
        for n, ok, d in RESULTS:
            if not ok:
                print(f"  FAIL: {n} | {d}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
