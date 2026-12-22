# -*- coding: utf-8 -*-
"""A5.4 事实预取测试（2026-12-12）
=================================

覆盖约定 §一.3：
  1. 人物 / 物品 / 地点查询 → 注入（另含线索 / 自身两类只读面）；
  2. 动作 / OOC / meta 不注入；clarify / 空输入不注入；
  3. 查询无结果 → 空串（``{"text": "", "facts": []}``）；
  4. 只读：挡写探针 + 快照前后逐项相等 + 审计条数不变；
  5. 不 import ``coc`` / ``main`` / ``engine.llm_client``（不调模型）；
  6. 开关：FACT_ROUTER 缺省 1 = 开；显式 1 = 开；显式 0 = 关（回退）。

运行：``python -B tests/test_fact_router.py``
只依赖 engine.state_store（造状态）+ engine.fact_router；不装配引擎、不联网、
不写存档/日志、不碰端口。
"""
from __future__ import annotations

import ast
import importlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_MODULES_BEFORE_IMPORT = set(sys.modules)

from engine.state_store import StateStore  # noqa: E402
from engine import fact_router as _fact_router_mod  # noqa: E402
from engine.fact_router import route_facts  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
ENGINE_FILE = ROOT / "engine" / "fact_router.py"
TEST_FILE = Path(__file__).resolve()
HEADER = "【相关记录】"

# 只读探针允许访问的 state 方法（多一个都算越界）
_READ_METHODS = {
    "get_entity", "list_entities", "find_entity_by_name", "get_data",
    "get_tags", "entities_with_tag", "get_events", "get_round",
    "list_types", "audit_tail", "snapshot", "list_foundation",
    "get_foundation_layer",
}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


class _ReadOnlyProbe:
    """挡写探针：只放行 _READ_METHODS，其余 state 属性一律报错。"""

    def __init__(self, inner) -> None:
        object.__setattr__(self, "_inner", inner)

    def __getattr__(self, name: str):
        if name not in _READ_METHODS:
            raise AssertionError(f"事实预取访问了非只读方法：{name}")
        return getattr(object.__getattribute__(self, "_inner"), name)


# ============================================================
# 测试夹具：1 PC / 1 NPC / 1 物品 / 1 地点 / 1 线索 / 1 条目
# ============================================================
def build_state() -> dict:
    store = StateStore()
    store.register_type("clue", 1, "线索板")
    store.register_type("entity_entry", 1, "实体条目")

    torch = store.create_entity(
        "item", {"core": {"name": "手电筒", "brief": "初始携带"}}, source="test")
    place = store.create_entity(
        "place", {"core": {"name": "码头", "brief": "海边的木栈桥"}}, source="test")
    npc = store.create_entity(
        "npc", {"core": {"name": "老周", "brief": "码头看守"},
                "placement": {"coord": "scene/码头/栈桥"}}, source="test")
    pc = store.create_entity(
        "pc",
        {"core": {"name": "林远", "hp": 11, "hp_max": 12, "san": 55,
                  "san_max": 99, "status": "健康", "possessions": [torch]},
         "rule": {"skills": {"侦查": 50}}},
        source="test")
    store.set_data("world_foundation", "pc_id", pc, source="test")
    store.set_data("clue", "board", {
        "clue_1": {"id": "clue_1", "name": "灯塔日志",
                   "content": "日志最后几页被撕掉", "round": 2},
    }, source="test")
    store.set_data("entity_entry", npc, {"entries": [
        {"entry_id": f"{npc}_e1", "kind": "identity",
         "content": "老周，码头看守", "quote": "",
         "round": 1, "valid_from": 1, "valid_to": 0, "superseded_by": ""},
    ]}, source="test")
    return {"store": store, "pc": pc, "npc": npc,
            "item": torch, "place": place}


# ============================================================
# 1. 查询注入：人物 / 物品 / 地点 / 线索 / 自身
# ============================================================
def test_query_injection() -> None:
    fx = build_state()
    store = fx["store"]

    result = route_facts("老周是谁", store)
    facts = result.get("facts") or []
    check("人物查询·注入一条人物记录（老周）",
          set(result) == {"text", "facts"}
          and result.get("text", "").startswith(HEADER)
          and "老周" in result.get("text", "")
          and "码头看守" in result.get("text", "")
          and len(facts) == 1 and facts[0].get("kind") == "person"
          and facts[0].get("name") == "老周",
          str(result))

    result = route_facts("手电筒有什么", store)
    facts = result.get("facts") or []
    check("物品查询·注入一条物品记录（手电筒）",
          "手电筒" in result.get("text", "")
          and len(facts) == 1 and facts[0].get("kind") == "item"
          and facts[0].get("name") == "手电筒",
          str(result))

    result = route_facts("码头在哪", store)
    facts = result.get("facts") or []
    check("地点查询·注入一条地点记录（码头）",
          "码头" in result.get("text", "")
          and len(facts) == 1 and facts[0].get("kind") == "place"
          and facts[0].get("name") == "码头",
          str(result))

    result = route_facts("日志里写了什么", store)
    facts = result.get("facts") or []
    check("线索查询·注入线索板记录（灯塔日志）",
          "灯塔日志" in result.get("text", "")
          and len(facts) == 1 and facts[0].get("kind") == "clue",
          str(result))

    result = route_facts("我的SAN是多少", store)
    facts = result.get("facts") or []
    check("自身查询·注入 PC 摘要（林远 / SAN 55）",
          "林远" in result.get("text", "")
          and "SAN 55/99" in result.get("text", "")
          and len(facts) == 1 and facts[0].get("kind") == "self"
          and "手电筒" in result.get("text", ""),
          str(result))

    raw = result.get("facts")
    try:
        roundtrip = json.loads(json.dumps(raw, ensure_ascii=False)) == raw
        err = "" if roundtrip else "往返不一致"
    except (TypeError, ValueError) as exc:      # 不可序列化即失败，报原文
        roundtrip, err = False, f"{type(exc).__name__}: {exc}"
    check("返回 facts 可 JSON 序列化（dumps → loads 往返一致）", roundtrip, err)


# ============================================================
# 2. 非 query（动作 / OOC / meta / clarify）不注入
# ============================================================
def test_non_query_no_injection() -> None:
    store = build_state()["store"]
    empty = {"text": "", "facts": []}

    for label, text in (
        ("动作", "打开门"),
        ("OOC", "// 老周是谁？"),
        ("meta", "系统规则是什么"),
        ("clarify", "嗯"),
        ("空串", ""),
        ("非文本", None),
    ):
        result = route_facts(text, store)
        check(f"非 query·{label} 不注入（严格空结果）",
              result == empty, str(result))

    result = route_facts("阿七是谁", store)
    check("query 无结果·查无此人 → 空串（不猜、不编）",
          result == empty, str(result))


# ============================================================
# 3. 只读：挡写探针 + 快照 + 审计
# ============================================================
def test_read_only() -> None:
    fx = build_state()
    store = fx["store"]
    audited = store.snapshot()
    audit_before = len(store.audit_tail(limit=10 ** 9))

    try:
        for text in ("老周是谁", "手电筒有什么", "码头在哪",
                     "日志里写了什么", "我的SAN是多少", "打开门", ""):
            route_facts(text, _ReadOnlyProbe(store))
        probe_ok, probe_err = True, ""
    except AssertionError as exc:              # 探针拒绝 = 调了写接口
        probe_ok, probe_err = False, str(exc)

    check("只读·未调用任何非只读 state 方法（挡写探针）", probe_ok, probe_err)
    check("只读·预取前后状态快照逐项不变",
          store.snapshot() == audited,
          "snapshot 前后不一致（有写入）")
    check("只读·审计条数不变（预取不写审计）",
          len(store.audit_tail(limit=10 ** 9)) == audit_before,
          f"before={audit_before} after={len(store.audit_tail(limit=10 ** 9))}")

    # 改返回的 facts 不反写状态（QueryAPI 深拷贝口径）
    result = route_facts("老周是谁", store)
    result["facts"][0]["name"] = "改过的名字"
    result["facts"].append({"kind": "person", "name": "注入"})
    again = route_facts("老周是谁", store)
    check("只读·改返回 facts 后再查仍为原值（不反写）",
          again["facts"][0]["name"] == "老周"
          and len(again["facts"]) == 1
          and store.snapshot() == audited,
          str(again))


# ============================================================
# 4. 开关：FACT_ROUTER 缺省 1 = 开（显式 0 回退）
# ============================================================
def test_switch() -> None:
    saved = os.environ.get("FACT_ROUTER")
    try:
        os.environ.pop("FACT_ROUTER", None)
        mod = importlib.reload(_fact_router_mod)
        check("开关·未设 FACT_ROUTER → 缺省开（enabled()=True）",
              mod.FACT_ROUTER is True and mod.enabled() is True,
              f"FACT_ROUTER={mod.FACT_ROUTER!r}")

        os.environ["FACT_ROUTER"] = "1"
        mod = importlib.reload(_fact_router_mod)
        check("开关·FACT_ROUTER=1 → 开（enabled()=True）",
              mod.FACT_ROUTER is True and mod.enabled() is True,
              f"FACT_ROUTER={mod.FACT_ROUTER!r}")

        os.environ["FACT_ROUTER"] = "0"
        mod = importlib.reload(_fact_router_mod)
        check("开关·FACT_ROUTER=0 → 关（enabled()=False）",
              mod.FACT_ROUTER is False and mod.enabled() is False,
              f"FACT_ROUTER={mod.FACT_ROUTER!r}")
    finally:
        if saved is None:
            os.environ.pop("FACT_ROUTER", None)
        else:
            os.environ["FACT_ROUTER"] = saved
        importlib.reload(_fact_router_mod)

    # 开关只影响 game_loop 是否调用；route_facts 本身纯函数、与开关无关
    store = build_state()["store"]
    result = route_facts("老周是谁", store)
    check("开关·route_facts 本身不受开关影响（纯函数）",
          result.get("text", "").startswith(HEADER),
          str(result))


# ============================================================
# 5. 不 import coc / main / 不调模型
# ============================================================
def _import_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    return {name.split(".")[0] for name in imported}


def test_no_forbidden_imports() -> None:
    new_modules = set(sys.modules) - _MODULES_BEFORE_IMPORT
    forbidden = sorted(
        name for name in new_modules
        if name == "main" or name == "coc" or name.startswith("coc.")
        or name == "engine.llm_client" or name.startswith("engine.llm_client.")
    )
    check("导入面·未加载 coc / main / engine.llm_client（不调模型）",
          not forbidden, f"new_forbidden={forbidden}")

    engine_roots = _import_roots(ENGINE_FILE)
    check("导入面·fact_router.py 只 import 引擎模块（engine / __future__）",
          engine_roots <= {"engine", "__future__"},
          f"imports={sorted(engine_roots)}")

    test_roots = _import_roots(TEST_FILE)
    check("导入面·测试本体不 import coc / main",
          not (test_roots & {"coc", "main"}),
          f"imports={sorted(test_roots)}")


def main() -> int:
    print("A5.4 事实预取测试：")
    test_query_injection()
    test_non_query_no_injection()
    test_read_only()
    test_switch()
    test_no_forbidden_imports()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
