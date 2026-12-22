# -*- coding: utf-8 -*-
"""RoundBlueprint 最小切片：七断言 a-g。

审计 M2 第七节合同落地验证：
  a. core.possessions 唯一写入口仍是 inventory（蓝图/query_state 不新增写面）；
  b. query_state 写型意图拒绝、全部只读（调用前后 state_hash 不变）；
  c. KP 菜单冻结：register_entity/add_possession/acquire_item/read_context 不在，
     query_state 是唯一只读入口；
  d. 蓝图生成前后 state_hash 不变，字段可从 state 复算；
  e. 装配器六层显式计数（static/state/scene/tool_result/blueprint/control）；
  f. 基线读数（默认模块计划 26/22/4 等；不跑新的 50 轮作架构证据）；
  g. 无 AI 补注；provenance 标明程序来源/未补注，生成不调用 LLM。

运行：``python -X utf8 -B tests/test_roundblueprint_slice.py``
只用 Mock LLM + 临时存档目录；不联网、不写目标树产物。
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import tempfile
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

from config import ERROR_HINTS  # noqa: E402
from engine.context_assembler import (  # noqa: E402
    ContextAssembler, LAYER_COUNT, LAYER_ORDER,
)
from engine.llm_client import LLMClient  # noqa: E402
from engine import round_blueprint as rb  # noqa: E402
from coc import coc_mock  # noqa: E402
from coc import conditions as coc_conditions  # noqa: E402
from coc import entity_model, inventory  # noqa: E402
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


def _build_engine(tmp_saves: str):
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
    return engine


def _new_game(engine) -> str:
    stats = engine.rules.roll_stats()
    return engine.new_game({
        "name": "林远", "age": 27, "gender": "男",
        "bg": "来查访叔父死因的记者",
        "attributes": stats["attributes"],
        "skills": {**engine.rules.cfg["skills"]["defaults"],
                   "侦查": 50, "聆听": 50},
    })


def _ensure_type(state, name: str) -> None:
    try:
        state.register_type(name, 1, name)
    except Exception:      # noqa: BLE001 - 已注册即复用（测试夹具）
        pass


def _fixture(engine) -> dict:
    state = engine.state
    for type_name in ("clock", "npc_location", "extraction"):
        _ensure_type(state, type_name)
    state.set_round(3)
    place_id = state.create_entity(
        "place", {"core": {"name": "码头"}}, source="test-slice")
    state.set_data("clock", "now",
                   {"day": 3, "slot": "傍晚", "place": "码头"},
                   source="test-slice")
    pc = next(e for e in state.list_entities() if e["type"] == "pc")
    pc_id = str(pc["id"])
    item_id = state.create_entity(
        "item", {"core": {"name": "铜牌", "brief": "刻着编号", "status": "完好"}},
        source="test-slice")
    entity_model.set_placement(
        state, item_id, scene_id=place_id, importance="minor",
        owner_kind="scene", owner_id=place_id)
    # 入栏走唯一写面 inventory.add（夹具写入，非蓝图/回调写入）。
    inventory.add(state, pc, item_id, source="test-slice")
    entity_model.set_placement(
        state, item_id, owner_kind="holder", owner_id=pc_id)
    npc_id = state.create_entity(
        "npc", {"core": {"name": "老周", "brief": "码头看守"},
                "placement": {"scene_id": place_id}},
        source="test-slice")
    state.set_data("npc_location", "locations", {
        npc_id: {"npc_id": npc_id, "status": "present",
                 "last_known_place": "码头", "last_updated_round": 3},
    }, source="test-slice")
    coc_conditions.add_condition(state, "受伤", source="test-slice", round_no=3)
    return {"state": state, "place_id": place_id, "pc_id": pc_id,
            "item_id": item_id, "npc_id": npc_id}


# ============================================================
# a. inventory 唯一写面
# ============================================================
def test_a_inventory_sole_write_surface() -> None:
    print("-- a. inventory 唯一写面 --")
    pattern = re.compile(
        r"\bstate\.update_entity\([^)]*[\"']possessions[\"']", re.S)
    offenders: list[str] = []
    for folder in ("engine", "coc"):
        for path in (ROOT / folder).glob("*.py"):
            text = path.read_text(encoding="utf-8")
            if pattern.search(text):
                offenders.append(f"{folder}/{path.name}")
    check("PC core.possessions 的 state.update_entity 写面只在 coc/inventory.py",
          offenders == ["coc/inventory.py"], f"offenders={offenders}")
    inv_src = (ROOT / "coc" / "inventory.py").read_text(encoding="utf-8")
    check("唯一写面 inventory.ensure_owned/_write -> state.update_entity",
          "def ensure_owned(" in inv_src
          and 'state.update_entity(pid, {"core": {"possessions":' in inv_src,
          "ensure_owned/_write missing")
    rb_src = (ROOT / "engine" / "round_blueprint.py").read_text(encoding="utf-8")
    trunk_src = (ROOT / "coc" / "trunk_tools.py").read_text(encoding="utf-8")
    handler_block = trunk_src.split(
        "async def query_state", 1)[1].split(
        'gateway.register_tool(\n        "gen__query_state"', 1)[0]
    check("蓝图模块与 query_state 不引入 possessions 写路径",
          "update_entity(" not in rb_src
          and "ensure_owned(" not in rb_src
          and ".update_entity(" not in handler_block,
          "write path leaked into blueprint/query_state")


# ============================================================
# b. query_state 写型意图拒绝 / 只读
# ============================================================
async def test_b_query_state_readonly(engine, fx) -> None:
    print("-- b. query_state 写型意图拒绝 / 只读 --")
    state = fx["state"]
    item_id = fx["item_id"]
    before = rb.state_hash(state)

    write_methods = (
        "register_type", "create_entity", "update_entity", "set_entity_field",
        "delete_entity", "add_tag", "reinforce_tag", "remove_tag",
        "append_event", "set_data", "clear_data", "write_foundation",
        "set_round", "reset", "restore", "transaction",
    )
    originals: dict[str, object] = {}
    calls: list[str] = []

    def _wrap(name: str, original):
        def wrapper(*args, **kwargs):
            calls.append(name)
            return original(*args, **kwargs)
        return wrapper

    for name in write_methods:
        original = getattr(state, name, None)
        if callable(original):
            originals[name] = original
            setattr(state, name, _wrap(name, original))
    try:
        # 合法四状态模式（只读）
        holding = await engine.gateway.execute("gen__query_state",
                                               {"mode": "holding"})
        placement = await engine.gateway.execute(
            "gen__query_state", {"mode": "placement", "ref": "铜牌"})
        entity = await engine.gateway.execute(
            "gen__query_state", {"mode": "entity", "ref": item_id})
        condition = await engine.gateway.execute("gen__query_state",
                                                 {"mode": "condition"})
        check("holding 返回随身持有（无 error）",
              isinstance(holding, dict) and "error" not in holding
              and any("铜牌" == str(x) for x in holding.get("possessions", [])),
              str(holding)[:200])
        check("placement/entity 返回实体位置与摘要",
              placement.get("found") is True
              and placement.get("placement", {}).get("owner_kind") == "holder"
              and entity.get("found") is True
              and entity.get("name") == "铜牌",
              str({"placement": placement, "entity": entity})[:300])
        check("condition 返回玩家条件",
              isinstance(condition, dict) and "error" not in condition
              and "受伤" in condition.get("conditions", []),
              str(condition)[:200])

        index = await engine.gateway.execute("gen__query_state", {})
        rows = index.get("index") if isinstance(index, dict) else None
        check("无 mode 返回 9 项索引（四状态 + 五通道）",
              isinstance(rows, list) and len(rows) == 9
              and all(isinstance(row, dict) and row.get("mode")
                      and row.get("description") for row in rows),
              str(index)[:200])

        # 写型模式被拒（schema 枚举拒绝）且零写入
        rejected_modes = ("write", "acquire_item", "add_possession",
                          "update_entity", "set_hp", "delete_entity")
        bad_results = {}
        for mode in rejected_modes:
            bad_results[mode] = await engine.gateway.execute(
                "gen__query_state", {"mode": mode})
        check("写型 mode 全部被拒（返回 error/rejected）",
              all(isinstance(v, dict)
                  and ("error" in v or v.get("status") == "rejected")
                  for v in bad_results.values()),
              str(bad_results)[:300])

        # 合法 mode + 写型额外参数被 handler 白名单拒绝
        extra_write = await engine.gateway.execute(
            "gen__query_state",
            {"mode": "holding", "possessions": ["x"], "value": 999,
             "action": "add"})
        check("写型/未知参数被 query_state 白名单拒绝（read_only）",
              isinstance(extra_write, dict)
              and extra_write.get("reason") == "read_only"
              and "error" in extra_write,
              str(extra_write)[:200])

        # 蓝图生成也不写 state
        bp = rb.build_round_blueprint(state, round_no=3, target=item_id)
        check("蓝图对象生成成功（不触写）",
              isinstance(bp, dict) and bp.get("pc", {}).get("found") is True,
              str(bp)[:200])
        check("四状态模式/写型拒绝/蓝图期间零 state 写方法调用",
              calls == [], f"calls={calls}")

        # 五通道经统一入口不回归（旧 handler 会幂等 register_type 确保类型存在，
        # 该调用在类型已注册时零落库；这里以 state_hash 不变为只读判据）。
        channels = {
            "pc_profile": {},
            "foundation": {"keyword": "灯塔"},
            "content": {"keyword": "密码"},
            "npc_location": {"name": "老周"},
            "history": {"question": "老周"},
        }
        chan_results = {}
        for mode, extra in channels.items():
            chan_results[mode] = await engine.gateway.execute(
                "gen__query_state", {"mode": mode, **extra})
        check("五通道经 query_state 可用且无写错误",
              all(isinstance(v, dict) and "error" not in v
                  for v in chan_results.values()),
              str({k: v.get("error") for k, v in chan_results.items()
                   if isinstance(v, dict) and v.get("error")})[:200])
        check("五通道只读：只出现幂等 register_type，无实际写方法",
              set(calls) <= {"register_type"},
              f"calls={sorted(set(calls))}")
        after = rb.state_hash(state)
        check("query_state/蓝图调用前后 state_hash 不变",
              before == after, "state mutated")
    finally:
        for name, original in originals.items():
            setattr(state, name, original)


# ============================================================
# c. 菜单冻结
# ============================================================
def test_c_menu_freeze(engine) -> None:
    print("-- c. 菜单冻结 --")
    menu = _tool_names(engine.kp_tools())
    gw = _tool_names(engine.gateway.openai_tools())
    frozen = ("gen__register_entity", "trunk__add_possession",
              "gen__acquire_item", "gen__read_context",
              "gen__note_location")
    check("KP 菜单不含 register/add/acquire/read_context/note_location",
          all(n not in menu for n in frozen),
          f"present={[n for n in frozen if n in menu]}")
    check("旧 4 个 query 工具不在 KP 菜单",
          all(n not in menu for n in
              ("gen__query_foundation", "gen__query_content",
               "gen__query_pc_profile", "gen__query_npc_location")),
          f"menu={menu}")
    check("KP 菜单含 gen__query_state",
          "gen__query_state" in menu, f"menu={menu}")
    read_callbacks = {
        "gen__query_state", "gen__read_context", "gen__query_his",
        "gen__query_foundation", "gen__query_content",
        "gen__query_pc_profile", "gen__query_npc_location",
    }
    check("query_state 是 KP 菜单唯一只读 callback",
          (set(menu) & read_callbacks) == {"gen__query_state"},
          f"read_in_menu={sorted(set(menu) & read_callbacks)}")
    check("内部 handler/注册表保留（gateway 直调可用）",
          all(engine.gateway.has_tool(n) for n in
              ("gen__read_context", "gen__acquire_item",
               "gen__register_entity", "trunk__add_possession")),
          f"gw={gw}")
    # 网关 26 → 25；KP 菜单仍 14 件（单写面让位，不改菜单结构）。
    check("菜单 1 件 / 网关 25 件（Phase7 后只留 query_state；B=1 缺省不注册 note_location）",
          len(menu) == 1 and len(gw) == 25,
          f"menu={len(menu)} gw={len(gw)}")


# ============================================================
# d. 蓝图前后 state_hash 不变 / 字段复算
# ============================================================
def test_d_blueprint_hash_and_fields(fx) -> None:
    print("-- d. 蓝图前后 state_hash 不变 / 字段复算 --")
    state = fx["state"]
    item_id = fx["item_id"]
    before = rb.state_hash(state)
    bp = rb.build_round_blueprint(state, round_no=3, target=item_id)
    after = rb.state_hash(state)
    check("蓝图生成前后 state_hash 不变", before == after,
          f"before={before[:12]} after={after[:12]}")
    check("provenance.state_hash 等于生成前 state_hash",
          bp.get("provenance", {}).get("state_hash") == before,
          str(bp.get("provenance"))[:200])
    check("蓝图顶层字段齐全（紧凑字段）",
          set(bp) == set(rb.BLUEPRINT_FIELDS),
          f"keys={sorted(bp)}")

    pc = next(e for e in state.list_entities() if e["type"] == "pc")
    core = (pc.get("data") or {}).get("core") or {}
    check("pc 字段可从 state 复算",
          bp["pc"].get("id") == pc.get("id")
          and bp["pc"].get("name") == core.get("name")
          and bp["pc"].get("hp") == core.get("hp")
          and bp["pc"].get("san") == core.get("san")
          and bp["pc"].get("possessions") == inventory.names(state, pc),
          str(bp["pc"])[:300])
    check("scene/time 字段可从 state 复算",
          bp["scene"].get("name") == "码头"
          and "老周" in (bp["scene"].get("present") or [])
          and bp["time"].get("day") == 3
          and bp["time"].get("slot") == "傍晚",
          str({"scene": bp["scene"], "time": bp["time"]})[:300])
    by_input = rb.project_target(state, player_input="我拿起铜牌")
    check("单一目标解析：显式 target 与输入最长名均命中同一实体",
          bp["target"].get("found") is True
          and bp["target"].get("id") == item_id
          and bp["target"].get("name") == "铜牌"
          and by_input.get("id") == item_id,
          str({"target": bp["target"], "by_input": by_input})[:250])
    check("query 句柄列出 9 个模式（四状态 + 五通道）",
          bp["query"].get("entry") == "gen__query_state"
          and bp["query"].get("modes") == list(rb.QUERY_STATE_MODES)
          and len(bp["query"]["modes"]) == 9,
          str(bp["query"])[:200])
    check("四状态模式返回键是蓝图字段子集",
          set(rb.project_holding(state)) <= set(bp["pc"])
          and set(rb.project_condition(state)) <= set(bp["pc"])
          and set(rb.project_entity(state, item_id)) <= set(bp["target"])
          and set(rb.project_placement(state, item_id)) <= set(bp["target"]),
          str({"pc_keys": sorted(bp["pc"]),
               "target_keys": sorted(bp["target"])})[:300])
    text = rb.render_blueprint(bp)
    check("蓝图渲染非空且含场景/时间/目标/查询句柄",
          bool(text.strip()) and "场景：码头" in text
          and "时间：" in text and "目标：铜牌" in text
          and "gen__query_state" in text and len(text) <= 800,
          text[:300])


# ============================================================
# e. 六层显式计数
# ============================================================
async def test_e_six_layers() -> None:
    print("-- e. 六层显式计数 --")
    check("LAYER_ORDER 顺序静态/状态/场景/工具结果/蓝图/控制",
          tuple(LAYER_ORDER) == ("static", "state", "scene", "tool_result",
                                 "blueprint", "control"),
          f"order={LAYER_ORDER}")
    check("显式层数 = 6（无第 7 条装配路径）",
          LAYER_COUNT == 6 and len(LAYER_ORDER) == 6,
          f"count={LAYER_COUNT}")
    check("CONTEXT_BUDGET 含 blueprint 预算且六层预算齐全",
          isinstance(config.CONTEXT_BUDGET.get("blueprint"), int)
          and config.CONTEXT_BUDGET.get("blueprint") > 0
          and set(LAYER_ORDER) <= set(config.CONTEXT_BUDGET),
          str({k: v for k, v in config.CONTEXT_BUDGET.items()
               if k in LAYER_ORDER}))

    asm = ContextAssembler()
    check("debug_snapshot 层清单 = 六层",
          list(asm.debug_snapshot().keys()) == list(LAYER_ORDER),
          str(list(asm.debug_snapshot().keys())))
    check("内部层容器 = 六层（无额外层）",
          list(asm._layers.keys()) == list(LAYER_ORDER),
          str(list(asm._layers.keys())))
    for layer in LAYER_ORDER:
        asm.inject(layer, f"MARK-{layer}", priority=0, source="test")
    messages = asm.assemble([], "PLAYER")
    joined = "\n".join(str(m.get("content") or "") for m in messages)
    check("assemble 输出含全部六层标记",
          all(f"MARK-{layer}" in joined for layer in LAYER_ORDER),
          joined[:500])
    check("assemble 快照含【蓝图层】标题",
          "【蓝图层】" in joined, joined[:500])
    check("debug_snapshot 每层同步内容（六层均非空）",
          len(asm.debug_snapshot()) == 6
          and all(asm.debug_snapshot()[layer] for layer in LAYER_ORDER),
          str(asm.debug_snapshot())[:400])

    # game_loop 在 take/drop 与组装前注入 blueprint（独立 Mock 引擎跑一轮验证）
    with tempfile.TemporaryDirectory(prefix="roundblueprint-layer-") as tmp:
        round_engine = _build_engine(tmp)
        sid = _new_game(round_engine)
        captured: dict = {}
        orig_assemble = round_engine.assembler.assemble

        def _record_assemble(history, player_input, *args, **kwargs):
            msgs = orig_assemble(history, player_input, *args, **kwargs)
            captured["messages"] = msgs
            return msgs

        round_engine.assembler.assemble = _record_assemble
        events = []
        try:
            async for ev in round_engine.process_round(sid, "__START__"):
                events.append(ev)
        finally:
            round_engine.assembler.assemble = orig_assemble
        snap = round_engine.assembler.debug_snapshot()
        msgs = captured.get("messages") or []
        check("game_loop 一轮的注入 messages 含【蓝图层】",
              any("【蓝图层】" in str(m.get("content") or "") for m in msgs),
              f"blueprint_layer={snap.get('blueprint')}")
        check("Mock 一轮正常 done",
              any(e.get("type") == "done" for e in events),
              str([e.get("type") for e in events][:20]))


# ============================================================
# f. 基线读数（不跑新的 50 轮作架构证据）
# ============================================================
def test_f_baseline_readings(engine) -> None:
    print("-- f. 基线读数 --")
    defaults = dict(getattr(config, "MODULE_DEFAULTS", {}))
    enabled = sorted(k for k, v in defaults.items() if v)
    disabled = sorted(k for k, v in defaults.items() if not v)
    check("默认模块计划 26 个 / 22 开 / 4 关（审计 M1 基线）",
          len(defaults) == 26 and len(enabled) == 22 and len(disabled) == 4,
          f"count={len(defaults)} on={len(enabled)} off={len(disabled)}")
    check("4 个默认关闭模块保持封存（不借切片改默认）",
          disabled == ["absurdity_check", "emotional_response",
                       "personality_mask", "player_state_awareness"],
          f"disabled={disabled}")
    check("核心状态类型仍为 4 种（审计 M1 基线）",
          len(getattr(config, "CORE_STATE_TYPES", {})) == 4,
          str(list(getattr(config, "CORE_STATE_TYPES", {}))))
    # 由 assembly 装配。
    check("引擎仍注册 29 个模块对象（26 MODULE_CLASSES + scene_graph + recall_contract + location_authority）",
          len(engine.bus.all_modules()) == 29,
          f"modules={len(engine.bus.all_modules())}")
    # 50 轮基线读数由既有测试/另行运行承载，本断言只固定可复算的默认表；
    # 不以单次 50 轮无错误当架构通过证据。
    check("基线相关既有回归测试文件在位",
          all((ROOT / "tests" / n).is_file() for n in (
              "test_possessions_flow.py", "test_read_context_channel.py",
              "test_coc_smoke.py", "test_tool_obligation.py")),
          "baseline tests missing")


# ============================================================
# g. 无 AI 补注；若启用补注须 provenance
# ============================================================
def test_g_no_ai_annotation(fx) -> None:
    print("-- g. 无 AI 补注；未来补注须 provenance --")
    state = fx["state"]
    llm_calls: list[str] = []
    orig_stream = getattr(LLMClient, "stream_chat", None)
    orig_chat = getattr(LLMClient, "chat", None)

    async def _boom_stream(self, *args, **kwargs):
        llm_calls.append("stream_chat")
        raise AssertionError("RoundBlueprint 不得调用 LLM")

    async def _boom_chat(self, *args, **kwargs):
        llm_calls.append("chat")
        raise AssertionError("RoundBlueprint 不得调用 LLM")

    if callable(orig_stream):
        LLMClient.stream_chat = _boom_stream
    if callable(orig_chat):
        LLMClient.chat = _boom_chat
    try:
        before = rb.state_hash(state)
        bp = rb.build_round_blueprint(state, round_no=3)
        after = rb.state_hash(state)
    finally:
        if callable(orig_stream):
            LLMClient.stream_chat = orig_stream
        if callable(orig_chat):
            LLMClient.chat = orig_chat

    prov = bp.get("provenance") or {}
    check("生成蓝图不调用任何 LLM 方法",
          llm_calls == [], f"llm_calls={llm_calls}")
    check("provenance 标明程序来源 / 未补注",
          prov.get("source") == "program"
          and prov.get("generator") == "engine.round_blueprint"
          and prov.get("ai_augmented") is False
          and bool(prov.get("state_hash"))
          and "round" in prov,
          str(prov)[:300])
    check("provenance 带轮次与 state_hash，且生成对 state 零写入",
          prov.get("round") == 3 and before == after,
          f"round={prov.get('round')} hash_equal={before == after}")

    # 未来若启用 AI 补注：必须显式 provenance 且零写入；本次不实现补注，
    # 因此检查当前蓝图中没有带 annotation/model 的字段（无半成品补注面）。
    def _has_ai_field(node) -> bool:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("ai_annotation", "annotation", "model"):
                    return True
                if _has_ai_field(value):
                    return True
        elif isinstance(node, list):
            return any(_has_ai_field(item) for item in node)
        return False

    check("本次蓝图无 AI 补注字段（未来启用须带 provenance）",
          _has_ai_field(bp) is False, str(bp)[:300])


async def main() -> int:
    print("RoundBlueprint 最小切片（七断言 a-g）：")
    with tempfile.TemporaryDirectory(prefix="roundblueprint-slice-") as tmp_saves:
        engine = _build_engine(tmp_saves)
        _new_game(engine)
        fx = _fixture(engine)
        test_a_inventory_sole_write_surface()
        await test_b_query_state_readonly(engine, fx)
        test_c_menu_freeze(engine)
        test_d_blueprint_hash_and_fields(fx)
        await test_e_six_layers()
        test_f_baseline_readings(engine)
        test_g_no_ai_annotation(fx)

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
