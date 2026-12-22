# -*- coding: utf-8 -*-
"""待确认实体转正补写地基（structured_extraction）：验收
====================================================================


覆盖
----
U01 旧路径（无 builder，默认开关 0）：转正后实体 / 标签 / 事件 / 位置 / 地基
    均存在；world_foundation["entity:<id>"] 的 payload 为 name/type/brief/round；
U02 payload 与直接登记路径一致：同一 name/type/brief/round 下，转正补写的地基值
    与 gen__register_entity 成功后的地基值逐字段相等；
U03 builder 路径（开关 1 + 提案作用域）：提案 ops 含 create_entity + write_foundation
    （payload 同上）、提交后实体/标签/事件/位置/地基均落盘、无 tmp: 残留；
U04 静态断言：_try_upgrade 双分支分别走 builder.write_foundation /
    ctx.state.write_foundation；开关缺省 0；
U05 本次测试不新增目标树 logs/saves/pyc。

运行：``python -X utf8 -B tests/test_structured_upgrade_foundation.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只落「该实体已存在」这一客观事实，不判叙事；
· AI 判断权保留：转正只按既有引用阈值，不新增预判/接管；
· 唯一写口 / 剃刀：复用既有 write_foundation 与同一 payload 形状，不新增类型/op/层；
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，两分支各自走既有写口。
"""
from __future__ import annotations

import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine.game_loop import Engine  # noqa: E402
from engine.module_bus import ModuleBus  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.structured_extraction import StructuredExtraction  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
SID = "s-upgrade-entity-foundation"
ROUND = 5
NAME = "守夜人"
BRIEF = "守夜人（待确认）"
EXPECTED_PAYLOAD = {"name": NAME, "type": "npc", "brief": BRIEF, "round": ROUND}

_TREE_BEFORE: tuple[list[str], list[str], list[str]] | None = None


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 700) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def _tree_runtime_files() -> tuple[list[str], list[str], list[str]]:
    logs = sorted(str(p) for p in (ROOT / "logs").rglob("*") if p.is_file()) \
        if (ROOT / "logs").exists() else []
    saves = sorted(str(p) for p in (ROOT / "saves").rglob("*") if p.is_file()) \
        if (ROOT / "saves").exists() else []
    pyc = sorted(str(p) for p in ROOT.rglob("*")
                 if p.name == "__pycache__" or p.suffix in (".pyc", ".pyo"))
    return logs, saves, pyc


@contextmanager
def env_switch(value: str | None):
    old = os.environ.get("TOOL_TWO_PHASE_ENABLED")
    if value is None:
        os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
    else:
        os.environ["TOOL_TWO_PHASE_ENABLED"] = str(value)
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
        else:
            os.environ["TOOL_TWO_PHASE_ENABLED"] = old


class FakeAssembler:
    def inject(self, *_args, **_kwargs) -> None:
        return None


class FakeEngine:
    """只提供 _run_round_end_hooks 需要的属性；避免整机装配。"""

    def __init__(self, bus: ModuleBus, gateway: ToolGateway, store: StateStore):
        self.bus = bus
        self.gateway = gateway
        self._store = store
        self._asm = FakeAssembler()

    def module_ctx(self, module_name: str, session_id: str, round_no: int) -> ModuleContext:
        return ModuleContext(
            self._store,
            AIPrimitives(self.bus, self.gateway, self._asm, module_name),
            self.bus, session_id, round_no)


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def make_store(round_no: int = ROUND) -> StateStore:
    store = StateStore()
    store.set_round(round_no)
    return store


def build(store: StateStore, round_no: int = ROUND):
    gateway = ToolGateway()
    bus = ModuleBus()
    module = StructuredExtraction()
    bus.register(module)
    bus.begin_round(SID)
    ctx = ModuleContext(store, AIPrimitives(bus, gateway, FakeAssembler(),
                                            module.name), bus, SID, round_no)
    module.on_register(ctx)
    return gateway, bus, module, ctx


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = SID, round_no: int = ROUND):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def run_hooks(bus: ModuleBus, gateway: ToolGateway, store: StateStore,
              text: str, tool_calls: list[dict] | None = None,
              round_no: int = ROUND) -> None:
    Engine._run_round_end_hooks(
        FakeEngine(bus, gateway, store), SID, round_no, text,
        list(tool_calls or []))


def seed_pending(store: StateStore, name: str = NAME, *, refs: int = 1,
                 etype: str = "npc", temp_id: str = "temp_1",
                 round_no: int = ROUND, brief_text: str = BRIEF) -> None:
    temp = list(store.get_data("extraction", "temp", []) or [])
    temp.append({"id": temp_id, "round": round_no, "kind": "pending_entity",
                 "name": name, "etype": etype, "brief": brief_text,
                 "status": "pending", "refs": refs})
    store.set_data("extraction", "temp", temp, source="test")


# ============================================================
# U01 旧路径（无 builder）
# ============================================================
def test_u01_old_path() -> None:
    print("-- U01 旧路径：转正后实体/标签/事件/位置/地基均存在 --")
    with env_switch(None):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        seed_pending(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        run_hooks(bus, gateway, store, f"{NAME}站在门口。")

        ent = store.find_entity_by_name(NAME) or {}
        ent_id = str(ent.get("id") or "")
        tags = store.get_tags(ent_id) if ent_id else []
        events = store.get_events(limit=50)
        locs = store.get_data("npc_location", "locations", {}) or {}
        found = store.get_data("world_foundation", f"entity:{ent_id}")
        check("U01 旧路径：转正实体存在（npc、core.name/brief 一致）",
              ent_id.startswith("npc_") and ent.get("type") == "npc"
              and (ent.get("data", {}).get("core") or {})
              == {"name": NAME, "brief": BRIEF},
              brief({"ent": ent}))
        check("U01 旧路径：标签与升级事件存在",
              any(t.get("tag") == "待确认转正" for t in tags)
              and any(e.get("action") == "待确认转正"
                      and e.get("target") == NAME
                      and e.get("detail") == f"temp_1 → {ent_id}"
                      for e in events),
              brief({"tags": tags, "events": events}))
        check("U01 旧路径：位置账本存在（无当前场景 → unknown）",
              locs.get(ent_id, {}).get("status") == "unknown"
              and locs.get(ent_id, {}).get("npc_id") == ent_id
              and locs.get(ent_id, {}).get("last_updated_round") == ROUND,
              brief({ent_id: locs.get(ent_id)}))
        check("U01 旧路径：地基 entity:<id> 存在且 payload 一致",
              found == EXPECTED_PAYLOAD
              and store.get_foundation_layer(f"entity:{ent_id}") == "global",
              brief({"foundation": found,
                     "layer": store.get_foundation_layer(f"entity:{ent_id}")}))


# ============================================================
# U02 payload 与直接登记路径一致
# ============================================================
def test_u02_payload_matches_direct() -> None:
    print("-- U02 payload 与直接登记路径一致（name/type/brief/round）--")
    with env_switch(None):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        seed_pending(store)
        gateway.begin_round(session_id=SID, round_no=ROUND)
        run_hooks(bus, gateway, store, f"{NAME}站在门口。")
        upgraded_ent = store.find_entity_by_name(NAME) or {}
        upgraded_id = str(upgraded_ent.get("id") or "")
        upgraded_found = store.get_data("world_foundation",
                                        f"entity:{upgraded_id}")

        direct_store = make_store()
        dg, dbus, _dm, _dc = build(direct_store)
        direct_id = direct_store.create_entity(
            "npc", {"core": {"name": NAME, "brief": BRIEF}},
            round_no=ROUND)
        dg.begin_round(session_id=SID, round_no=ROUND)
        run_hooks(dbus, dg, direct_store, "无关文本。", [
            {"name": "gen__register_entity",
             "result": {"registered": True, "entity_id": direct_id}}])
        direct_found = direct_store.get_data("world_foundation",
                                             f"entity:{direct_id}")
        check("U02 直接登记地基基准可用",
              direct_found == EXPECTED_PAYLOAD,
              brief({"direct_id": direct_id, "direct_found": direct_found}))
        check("U02 转正地基 payload == 直接登记地基 payload（逐字段）",
              upgraded_found == direct_found == EXPECTED_PAYLOAD
              and set(upgraded_found or {}) == {"name", "type", "brief", "round"},
              brief({"upgraded": upgraded_found, "direct": direct_found}))


# ============================================================
# U03 builder 路径（开关 1 + 提案作用域）
# ============================================================
def test_u03_builder_path() -> None:
    print("-- U03 builder 路径：提案 ops + 提交后地基/实体/标签/事件/位置 --")
    with env_switch("1"):
        store = make_store()
        gateway, bus, _module, _ctx = build(store)
        seed_pending(store)
        scope = open_scope(gateway, store)
        before = snap(store)
        run_hooks(bus, gateway, store, f"{NAME}站在门口。")

        prop = scope.proposals[0] if scope.proposals else None
        ops = prop.ops if prop is not None else []
        create_ops = [op for op in ops if op.get("op") == "create_entity"]
        tmp_id = str(create_ops[0].get("temp_id") or "") if create_ops else ""
        found_ops = [op for op in ops
                     if op.get("op") == "write_foundation"
                     and op.get("key") == f"entity:{tmp_id}"]
        check("U03 提案期不落盘（快照不变、无实体/地基）",
              snap(store) == before
              and store.find_entity_by_name(NAME) is None
              and f"entity:{tmp_id}" not in store.list_foundation(),
              brief({"proposals": len(scope.proposals),
                     "foundation": store.list_foundation()}))
        check("U03 builder 提案含 create_entity + write_foundation（payload 一致、layer=global）",
              len(create_ops) == 1 and tmp_id.startswith("tmp:")
              and len(found_ops) == 1
              and found_ops[0].get("value") == EXPECTED_PAYLOAD
              and found_ops[0].get("layer") == "global"
              and any(op.get("op") == "add_tag" and op.get("target") == tmp_id
                      and op.get("tag") == "待确认转正" for op in ops),
              brief({"create": create_ops, "found": found_ops,
                     "ops": ops}))

        rep = gateway.commit_proposals(state=store, final_text="终稿。")
        ent = store.find_entity_by_name(NAME) or {}
        ent_id = str(ent.get("id") or "")
        found = store.get_data("world_foundation", f"entity:{ent_id}")
        events = store.get_events(limit=50)
        locs = store.get_data("npc_location", "locations", {}) or {}
        check("U03 builder 提交成功：实体/标签/事件/位置/地基均存在",
              rep is not None and rep.rolled_back is False
              and ent_id.startswith("npc_")
              and any(t.get("tag") == "待确认转正"
                      for t in store.get_tags(ent_id))
              and any(e.get("action") == "待确认转正"
                      and e.get("target") == NAME for e in events)
              and locs.get(ent_id, {}).get("npc_id") == ent_id
              and found == EXPECTED_PAYLOAD
              and store.get_foundation_layer(f"entity:{ent_id}") == "global",
              brief({"ent": ent, "found": found, "events": events,
                     "locs": locs,
                     "foundation_keys": sorted(store.list_foundation().keys())}))
        check("U03 提交后状态无 tmp: 残留",
              "tmp:" not in json.dumps(store.snapshot(), ensure_ascii=False,
                                       default=str),
              brief({"foundation": store.list_foundation(),
                     "report": rep.public() if rep else None}))


# ============================================================
# U04 静态断言
# ============================================================
def test_u04_static() -> None:
    print("-- U04 静态断言：_try_upgrade 双分支 / 默认开关 --")
    source = (ROOT / "coc" / "structured_extraction.py").read_text(encoding="utf-8")
    try_upgrade = source.split("def _try_upgrade", 1)[1].split(
        "    # ======================================================\n"
        "    # NPC 位置字段", 1)[0]
    check("U04 _try_upgrade builder 分支走 builder.write_foundation",
          'builder.write_foundation(' in try_upgrade
          and 'f"entity:{ent_id}"' in try_upgrade
          and 'if _etype in ("item", "npc", "place"):' in try_upgrade,
          brief(try_upgrade[:900]))
    check("U04 _try_upgrade 旧分支走 ctx.state.write_foundation",
          'ctx.state.write_foundation(' in try_upgrade
          and 'source=self.name' in try_upgrade,
          brief(try_upgrade[-1100:]))
    check("U04 payload 四字段与直接登记同形（name/type/brief/round）",
          try_upgrade.count('"name": name, "type": _etype,') == 2
          and try_upgrade.count('"brief": entry.get("brief", ""), "round": round_no') == 2,
          brief(try_upgrade))
    check("U04 两阶段开关缺省 0（不改默认）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None
          and tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    global _TREE_BEFORE
    _TREE_BEFORE = _tree_runtime_files()
    print("待确认实体转正补写地基（structured_extraction）：")
    test_u01_old_path()
    test_u02_payload_matches_direct()
    test_u03_builder_path()
    test_u04_static()
    after = _tree_runtime_files()
    check("本次测试不新增目标树 logs/saves/pyc（只用临时目录）",
          _TREE_BEFORE is not None and after == _TREE_BEFORE,
          brief({"before": _TREE_BEFORE, "after": after}))
    passed = sum(1 for _n, ok, _d in RESULTS if ok)
    failed = len(RESULTS) - passed
    print(f"\n通过 {passed} 项，失败 {failed} 项")
    for name, ok, detail in RESULTS:
        if not ok:
            print(f"[FAIL] {name} | {detail}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
