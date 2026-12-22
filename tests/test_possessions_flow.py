# -*- coding: utf-8 -*-
"""possessions 全流程测试（2026-12-13）
========================================


覆盖约定 §一.1：

  1. **登记**：``item_appeared`` 创建 item 实体；同名再次出现复用同一实体
     （不重复建、不改旧 brief、不覆盖已有归属——已转 holder 的物品 scene 保持空，
     appeared 不再把它落回场景），且**不进 possessions**；
  2. **影子**：同一初始 state 上，旧工具 ``trunk__add_possession`` vs 新路径
     ``item_appeared`` + ``acquire_item``：
       · 已登记组（两侧都先 appeared 登记）→ 核心状态应 0 差异；
       · 未登记组（appeared 前）→ 旧工具按存在门槛拒（item_not_registered），
         新路径先造物再入栏 → 核心差异**逐项记录**，不合并成一句“不等价”；
  3. **切换**：此后只用新路径（item_appeared + acquire_item），不调旧工具；
  4. **回归**：possessions 一致（raw core.possessions == inventory.ids）、
     无重复（ID / 名字去重后数量不变）、无造物（acquire 未登记物品零写入、
     不建实体；重复 acquire 不新增实体）；
  5. **投影**：``inventory.names`` / ``build_fact_sheet`` /
     ``engine.query_api.QueryAPI.self_state`` 三处都出现该物品；
     投影读的是实体表当前值（入栏后立即可见），不是写入口的返回快照；
  6. **差异逐项**：字段级 path / 旧工具 / 新路径，按 事件 / 审计 / 核心状态
     分类汇总。

边界
----
· 只跑测试，不接生产：不 import main / engine.game_loop；不装配 Engine、
  不联网、不写存档、不碰端口（8000）、不跑 30 轮；
· 真实工具经 ``engine.tool_gateway.ToolGateway.execute``（与生产同一入口）；
· 纯测试文件，生产路径不 import 它；删除即退场。

运行：``python -X utf8 -B tests/test_possessions_flow.py``
（必须 ``-B``：目标树不允许生成 __pycache__/*.pyc。）

宪法依据
--------
· 分工原则：程序判「实体在不在 / 登记没登记 / 栏里有没有」；测试只比较客观
  状态，不判断哪种入口更“对”。
· AI 判断权保留：未登记物品由程序拒绝（item_not_registered），测试不给生产
  加兜底、不替 AI 补建。
· 程序=物理支柱：同一事件两条写路径的状态差异必须落成可复跑清单，
  不靠叙事自洽。
· 有序度：不追求两侧全等——事件 / 审计按写入口天然不同，只要求核心状态
  在已登记组一致。
· 可证伪优先：每条差异写成字段级 path/旧工具/新路径，复跑任一条被推翻
  即可改判。
· 开关法：本文件是纯测试，生产路径不 import 它。
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config as _config  # noqa: E402  事实块头/行标签开关（只读，不改默认值）
from coc import entity_model  # noqa: E402  坐标只读（造物归场景断言）
from coc import entity_scan  # noqa: E402  场景指针（生产侧唯一写入面）
from coc import inventory  # noqa: E402  物品栏唯一读写面
from coc.event_apply import apply_event  # noqa: E402  新路径写入口
from coc.rules_engine import RulesEngine  # noqa: E402
from coc.trunk_tools import register_trunk_tools  # noqa: E402  旧工具
from engine.narrative.fact_sheet import build_fact_sheet  # noqa: E402  投影①
from engine.query_api import QueryAPI  # noqa: E402  投影③
from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
DIFFS: list[dict] = []
AUDIT_LIMIT = 100000
EVENT_LIMIT = 100000
APPAREL_BRIEF = "齿口磨圆的黄铜钥匙"


# ============================================================
# 检查 / 差异记录
# ============================================================
def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def brief(value) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(value)
    return text[:280]


def _short(value) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(value)
    return text[:120]


def _walk(left, right, path: str) -> list[dict]:
    """逐字段对比，返回差异清单（path / old / new）。"""
    out: list[dict] = []
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(set(left) | set(right)):
            child = f"{path}.{key}" if path else str(key)
            if key not in left:
                out.append({"path": child, "old": "<缺失>", "new": right[key]})
            elif key not in right:
                out.append({"path": child, "old": left[key], "new": "<缺失>"})
            else:
                out.extend(_walk(left[key], right[key], child))
        return out
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            out.append({"path": path + ".len", "old": len(left),
                        "new": len(right)})
        for index, (a, b) in enumerate(zip(left, right)):
            out.extend(_walk(a, b, f"{path}[{index}]"))
        return out
    if type(left) is not type(right) or left != right:
        out.append({"path": path, "old": left, "new": right})
    return out


DIFF_CLASSES = (
    ("事件", ("events",)),
    ("审计", ("audit",)),
    ("核心状态", ("possessions", "possession_names", "item_entities")),
)


def classify_diff(diff: dict) -> str:
    path = diff["path"]
    for label, keys in DIFF_CLASSES:
        if any(("." + key) in path or path.endswith(key) for key in keys):
            return label
    return "其他"


def record_diff(section: str, old_view: dict, new_view: dict) -> list[dict]:
    diffs = _walk(old_view, new_view, section)
    DIFFS.extend(diffs)
    print(f"  [DIFF] {section}：{len(diffs)} 项")
    for item in diffs:
        print(f"    - {item['path']}: old={_short(item['old'])} "
              f"new={_short(item['new'])}")
    return diffs


# ============================================================
# fixture / 状态视图
# ============================================================
def seeded() -> tuple[StateStore, str]:
    """独立 StateStore + 同一初始 PC（物品实体由 item_appeared 造，不预置）。"""
    store = StateStore()
    pc = store.create_entity(
        "pc",
        {"core": {"name": "林远", "hp": 10, "hp_max": 12, "san": 55,
                  "san_max": 60, "status": "正常",
                  "skills": {"侦查": 50, "聆听": 45}}},
        source="test")
    return store, pc


def with_scene(store: StateStore, name: str = "旧宅") -> str:
    """建 place 实体并把当前场景指针指过去（生产侧唯一写入面）。"""
    pid = store.create_entity("place", {"core": {"name": name}}, source="test")
    entity_scan.set_scene_active(store, pid, 0)
    return pid


def appeared(store: StateStore, name: str, brief_text: str = APPAREL_BRIEF,
             round_no: int = 1) -> dict:
    """新路径第一步：``item_appeared`` 只造物（建 item 实体）、不入栏。"""
    return apply_event(store,
                       {"type": "item_appeared", "item_name": name,
                        "brief": brief_text},
                       round_no=round_no)


def acquired(store: StateStore, name: str, event_id: str,
             round_no: int = 1) -> dict:
    """新路径第二步：``acquire_item`` 只收已登记物品。"""
    return apply_event(store,
                       {"type": "acquire_item", "item_name": name,
                        "event_id": event_id},
                       round_no=round_no)


def baseline(store: StateStore) -> dict:
    return {
        "audit": len(store.audit_tail(limit=AUDIT_LIMIT)),
        "events": len(store.get_events(limit=EVENT_LIMIT)),
    }


def view(store: StateStore, pc_id: str, base: dict) -> dict:
    """操作后的可比状态：物品栏 + 物品实体 + 增量审计 + 增量事件。"""
    entity = store.get_entity(pc_id) or {}
    core = ((entity.get("data") or {}).get("core") or {})
    items = []
    for ent in store.list_entities(only_world=False):
        if ent.get("type") != "item":
            continue
        item_core = ((ent.get("data") or {}).get("core") or {})
        items.append({"id": ent.get("id"), "name": item_core.get("name"),
                      "brief": item_core.get("brief")})
    audits = []
    for entry in store.audit_tail(limit=AUDIT_LIMIT)[base["audit"]:]:
        audits.append({k: v for k, v in entry.items() if k != "ts"})
    events = []
    for event in store.get_events(limit=EVENT_LIMIT)[base["events"]:]:
        events.append({k: event.get(k) for k in
                       ("round", "actor", "target", "action", "detail")})
    return {
        "possessions": list(core.get("possessions") or []),
        "possession_names": inventory.names(store, entity),
        "item_entities": items,
        "events": events,
        "audit": audits,
    }


def item_entities(store: StateStore) -> list[dict]:
    return [ent for ent in store.list_entities(only_world=False)
            if ent.get("type") == "item"]


def item_by_name(store: StateStore, name: str) -> dict | None:
    for ent in item_entities(store):
        if str(((ent.get("data") or {}).get("core") or {}).get("name")) == name:
            return ent
    return None


def scene_of(store: StateStore, entity_id: str) -> str:
    rec = entity_model.get_placement(store, entity_id) or {}
    return str(rec.get("scene_id") or "")


def sheet_item_line(text: str) -> str:
    """事实块里的物品行（旧头「物品：」/ 新头「随身：」都认；无则空串）。"""
    for line in text.splitlines():
        if line.startswith(("物品：", "随身：")):
            return line
    return ""


def tool_gateway(store: StateStore) -> ToolGateway:
    """真实网关：只注册 trunk 三工具（旧工具写路径）。"""
    gateway = ToolGateway()
    rules = RulesEngine()
    rules.setup_tools(gateway, store)
    register_trunk_tools(gateway, store, rules)
    return gateway


def run_tool(gateway: ToolGateway, name: str, args: dict) -> dict:
    return asyncio.run(gateway.execute(name, args))


def core_state_paths(diffs: list[dict]) -> list[str]:
    return [d["path"] for d in diffs if classify_diff(d) == "核心状态"]


# ============================================================
# 1. 登记：item_appeared 创建 / 复用 item 实体
# ============================================================
def test_register() -> None:
    print("-- 1. 登记 item_appeared --")
    store, pc = seeded()
    scene = with_scene(store)

    first = appeared(store, "黄铜钥匙")
    ent = item_by_name(store, "黄铜钥匙")
    check("item_appeared：ok/applied=True", first["ok"] is True
          and first["applied"] is True, brief(first))
    check("item_appeared：建 item 实体（type=item / name / brief）",
          ent is not None and ent.get("type") == "item"
          and ent["data"]["core"]["name"] == "黄铜钥匙"
          and ent["data"]["core"]["brief"] == APPAREL_BRIEF,
          brief(ent))
    check("item_appeared：归当前场景（placement.scene_id = 场景 id）",
          ent is not None and scene_of(store, ent["id"]) == scene,
          f"scene={scene} placement={brief(entity_model.get_placement(store, ent['id']) if ent else None)}")
    check("item_appeared：不进 possessions",
          inventory.ids(store.get_entity(pc)) == [],
          brief(inventory.ids(store.get_entity(pc))))

    eid = ent["id"] if ent else ""
    second = appeared(store, "黄铜钥匙")           # 同名再出现：复用旧实体
    again = item_by_name(store, "黄铜钥匙")
    check("item_appeared 复用：同一实体 id、实体数仍 1",
          len(item_entities(store)) == 1
          and again is not None and again["id"] == eid,
          f"count={len(item_entities(store))} id={again['id'] if again else None}")
    check("item_appeared 复用：不改旧 brief、不入栏",
          again is not None
          and again["data"]["core"]["brief"] == APPAREL_BRIEF
          and inventory.ids(store.get_entity(pc)) == [],
          brief(again))
    check("item_appeared 复用：坐标仍停在原场景（不覆盖）",
          again is not None and scene_of(store, again["id"]) == scene,
          brief(entity_model.get_placement(store, again["id"]) if again else None))
    check("item_appeared 复用：第二次 applied=False（无新增写入）",
          second["ok"] is True and second["applied"] is False
          and second["reason"] == "no_state_change", brief(second))


# ============================================================
# 2. 影子：旧工具 vs 新路径（同一初始 state）
# ============================================================
def test_shadow_registered() -> None:
    """2a 已登记组：两侧都先 appeared 登记，fair 比较写路径。"""
    print("-- 2a. 影子 · 已登记（旧 trunk vs 新 acquire）--")
    old_store, old_pc = seeded()
    with_scene(old_store)
    appeared(old_store, "黄铜钥匙")
    new_store, new_pc = seeded()
    with_scene(new_store)
    appeared(new_store, "黄铜钥匙")

    old_base = baseline(old_store)
    new_base = baseline(new_store)
    gateway = tool_gateway(old_store)
    old_result = run_tool(gateway, "trunk__add_possession",
                          {"name": "黄铜钥匙", "reason": "从抽屉里取出"})
    new_result = acquired(new_store, "黄铜钥匙", "evt-acq-shadow-registered-1")
    old_view = view(old_store, old_pc, old_base)
    new_view = view(new_store, new_pc, new_base)

    check("已登记：旧工具成功并返回 entity_id=item_1",
          old_result.get("entity_id") == "item_1", brief(old_result))
    check("已登记：新路径 ok/applied=True",
          new_result["ok"] is True and new_result["applied"] is True,
          brief(new_result))
    check("已登记：possessions 一致（两侧同为 ['item_1']）",
          old_view["possessions"] == new_view["possessions"] == ["item_1"],
          f"old={old_view['possessions']} new={new_view['possessions']}")
    check("已登记：显示名一致（两侧同为 ['黄铜钥匙']）",
          old_view["possession_names"] == new_view["possession_names"]
          == ["黄铜钥匙"],
          f"old={old_view['possession_names']} new={new_view['possession_names']}")
    check("已登记：物品实体 id/name/brief 一致（复用 appeared 的 brief）",
          old_view["item_entities"] == new_view["item_entities"],
          f"old={brief(old_view['item_entities'])} "
          f"new={brief(new_view['item_entities'])}")
    check("已登记：旧工具返回的 possessions 是写前快照（空表，非状态差异）",
          old_result.get("possessions") == [], brief(old_result))
    diffs = record_diff("影子·已登记", old_view, new_view)
    check("已登记：核心状态 0 差异（写路径只分事件/审计）",
          core_state_paths(diffs) == [],
          f"core={brief(core_state_paths(diffs))}")
    check("已登记：剩余差异只在事件/审计",
          all(classify_diff(d) in ("事件", "审计") for d in diffs) and bool(diffs),
          f"classes={sorted({classify_diff(d) for d in diffs})}")


def test_shadow_unregistered() -> None:
    """2b 未登记组：同一初始 state（无 item），旧工具 vs 新路径两步。"""
    print("-- 2b. 影子 · 未登记（旧 trunk vs 新 appeared+acquire）--")
    old_store, old_pc = seeded()
    with_scene(old_store)
    new_store, new_pc = seeded()
    with_scene(new_store)
    old_base = baseline(old_store)
    new_base = baseline(new_store)

    gateway = tool_gateway(old_store)
    old_result = run_tool(gateway, "trunk__add_possession",
                          {"name": "黄铜钥匙", "reason": "从抽屉里取出"})
    create = appeared(new_store, "黄铜钥匙")
    new_result = acquired(new_store, "黄铜钥匙", "evt-acq-shadow-unregistered-1")
    old_view = view(old_store, old_pc, old_base)
    new_view = view(new_store, new_pc, new_base)

    check("未登记：旧工具按存在门槛拒绝（item_not_registered）",
          old_result.get("status") == "rejected"
          and old_result.get("reason") == "item_not_registered",
          brief(old_result))
    check("未登记：旧工具零写入（无物品实体 / 无入栏 / 无审计 / 无事件）",
          old_view["possessions"] == [] and old_view["item_entities"] == []
          and old_view["audit"] == [] and old_view["events"] == [],
          brief(old_view))
    check("未登记：新路径先 appeared 造物成功、造物时未入栏",
          create["ok"] is True and create["applied"] is True,
          brief(create))
    check("未登记：新路径 acquire 成功并入栏",
          new_result["ok"] is True and new_result["applied"] is True
          and new_view["possessions"] == ["item_1"],
          brief(new_result) + f" possessions={new_view['possessions']}")
    check("未登记：新路径物品实体为 1 件、名字正确",
          len(new_view["item_entities"]) == 1
          and new_view["item_entities"][0]["name"] == "黄铜钥匙",
          brief(new_view["item_entities"]))
    diffs = record_diff("影子·未登记", old_view, new_view)
    check("未登记：核心状态差异逐项记录（旧 0 件 / 新 1 件）",
          len(core_state_paths(diffs)) == 3
          and "影子·未登记.possession_names.len" in core_state_paths(diffs),
          f"core={brief(core_state_paths(diffs))}")


# ============================================================
# 3. 切换：此后只用新路径（item_appeared + acquire_item）
# ============================================================
def test_switch_new_path() -> tuple[StateStore, str]:
    print("-- 3. 切换 · 只用新路径 --")
    store, pc = seeded()
    scene = with_scene(store)

    step1 = appeared(store, "煤油灯", brief_text="玻璃罩熏黑的煤油灯")
    check("切换①：appeared 登记后未入栏、实体数 1",
          step1["applied"] is True and inventory.ids(store.get_entity(pc)) == []
          and len(item_entities(store)) == 1,
          brief(step1))
    step2 = acquired(store, "煤油灯", "evt-switch-1")
    check("切换②：acquire 入栏、possessions=['item_1']",
          step2["applied"] is True
          and inventory.ids(store.get_entity(pc)) == ["item_1"],
          brief(step2))

    step3 = appeared(store, "麻绳", brief_text="盘成一卷的麻绳")
    rope = item_by_name(store, "麻绳")
    check("切换③：appeared 第二件仍不入栏（栏里仍只有煤油灯）",
          step3["applied"] is True and rope is not None
          and inventory.ids(store.get_entity(pc)) == ["item_1"],
          brief(step3))
    # 投影读当前实体表（不是写入口快照）：麻绳已登记、未入栏 → 三处都不该显示它。
    mid_entity = store.get_entity(pc) or {}
    mid_names = inventory.names(store, mid_entity)
    mid_sheet = build_fact_sheet(store)
    mid_self = QueryAPI(store).self_state()
    check("切换③·投影实时：已登记未入栏的麻绳三处均不出现（只显示煤油灯）",
          mid_names == ["煤油灯"]
          and "麻绳" not in sheet_item_line(mid_sheet)
          and [p["name"] for p in (mid_self.get("possessions") or [])]
          == ["煤油灯"],
          f"names={brief(mid_names)} line={sheet_item_line(mid_sheet)!r} "
          f"self={brief(mid_self.get('possessions'))}")
    step4 = acquired(store, "麻绳", "evt-switch-2")
    check("切换④：acquire 第二件入栏（顺序追加）",
          step4["applied"] is True
          and inventory.ids(store.get_entity(pc)) == ["item_1", "item_2"],
          brief(step4))

    # 重复 acquire（新显式 id）= 新事件但状态不变；不新增、不去重成造物。
    step5 = acquired(store, "煤油灯", "evt-switch-3", round_no=2)
    check("切换⑤：重复 acquire 同物品 → applied=False（no_state_change）",
          step5["ok"] is True and step5["applied"] is False
          and step5["reason"] == "no_state_change", brief(step5))
    check("切换⑤：重复 acquire 后 possessions 仍 2 件、无重复",
          inventory.ids(store.get_entity(pc)) == ["item_1", "item_2"],
          brief(inventory.ids(store.get_entity(pc))))

    # 重复 appeared：复用实体、不改 brief、不新增；holder 后不重复落场景
    step6 = appeared(store, "煤油灯", brief_text="不该覆盖的描述")
    lamp = item_by_name(store, "煤油灯")
    lamp_placed = entity_model.get_placement(store, lamp["id"]) if lamp else {}
    check("切换⑥：重复 appeared 复用实体（brief 不覆盖、holder 后不重复 scene）",
          step6["ok"] is True and lamp is not None
          and lamp["data"]["core"]["brief"] == "玻璃罩熏黑的煤油灯"
          and len(item_entities(store)) == 2
          and lamp_placed.get("owner_kind") == "holder"
          and lamp_placed.get("owner_id") == pc
          and lamp_placed.get("scene_id") == "",
          f"step6={brief(step6)} placement={brief(lamp_placed)}")
    return store, pc


# ============================================================
# 4. 回归：possessions 一致 / 无重复 / 无造物
# ============================================================
def test_regression(store: StateStore, pc: str) -> None:
    print("-- 4. 回归 --")
    entity = store.get_entity(pc) or {}
    core = ((entity.get("data") or {}).get("core") or {})
    raw = list(core.get("possessions") or [])
    ids = inventory.ids(entity)
    names = inventory.names(store, entity)
    items = item_entities(store)

    check("回归：raw core.possessions 与 inventory.ids 逐字一致",
          raw == ids == ["item_1", "item_2"], f"raw={brief(raw)} ids={brief(ids)}")
    check("回归：ID 无重复（去重后数量不变）",
          len(ids) == len(set(ids)) == 2, brief(ids))
    check("回归：显示名无重复、与 ID 一一对应",
          len(names) == len(set(names)) == len(ids)
          and names == ["煤油灯", "麻绳"], brief(names))
    check("回归：物品实体数与持有件数一致（无多余实体）",
          len(items) == len(ids) == 2, brief([i["id"] for i in items]))
    check("回归：实体名与栏内显示名逐项一致",
          [i["data"]["core"]["name"] for i in items] == names,
          brief([i["data"]["core"]["name"] for i in items]))

    # 无造物：acquire 未登记物品 → 拒 + 零写入（快照逐字不变）。
    before_snapshot = store.snapshot()
    before_ids = inventory.ids(store.get_entity(pc))
    before_items = len(item_entities(store))
    rejected = acquired(store, "不存在的铁盒", "evt-regression-missing")
    check("回归·无造物：未登记 acquire → item_not_registered",
          rejected["ok"] is False and rejected["applied"] is False
          and rejected["reason"] == "item_not_registered", brief(rejected))
    check("回归·无造物：拒绝后快照逐字不变（零写入）",
          store.snapshot() == before_snapshot
          and inventory.ids(store.get_entity(pc)) == before_ids
          and len(item_entities(store)) == before_items
          and item_by_name(store, "不存在的铁盒") is None,
          f"ids={brief(inventory.ids(store.get_entity(pc)))} "
          f"items={len(item_entities(store))}")

    # 无重复：重复 acquire 不新增实体（第二件物品仍只 2 个实体）。
    before_items = len(item_entities(store))
    repeated = acquired(store, "麻绳", "evt-regression-repeat", round_no=3)
    check("回归·无重复：重复 acquire 不新增实体、不追加栏位",
          repeated["applied"] is False and len(item_entities(store)) == before_items
          and inventory.ids(store.get_entity(pc)) == ["item_1", "item_2"],
          brief(repeated))


# ============================================================
# 5. 投影：inventory.names / build_fact_sheet / QueryAPI.self_state
# ============================================================
def test_projection(store: StateStore, pc: str) -> None:
    print("-- 5. 投影 --")
    entity = store.get_entity(pc) or {}
    names = inventory.names(store, entity)
    check("投影① inventory.names：['煤油灯','麻绳']",
          names == ["煤油灯", "麻绳"], brief(names))

    sheet = build_fact_sheet(store)
    line = sheet_item_line(sheet)
    legacy = bool(getattr(_config, "FACT_SHEET_LEGACY_HEADER", False))
    expected = ("物品：" if legacy else "随身：") + "煤油灯、麻绳"
    check("投影② build_fact_sheet：物品行 = 期望行（含两件）",
          line == expected, f"line={line!r} expected={expected!r}")
    check("投影② build_fact_sheet：头两行存在且表内含两件物品名",
          sheet.startswith(("【此刻", "【事实清单·以本表为准】"))
          and "煤油灯" in sheet and "麻绳" in sheet,
          brief(sheet))

    api = QueryAPI(store)
    state = api.self_state()
    possessions = state.get("possessions") or []
    check("投影③ QueryAPI.self_state：found=True",
          state.get("found") is True, brief(state))
    check("投影③ QueryAPI.self_state：possessions=[{'id','name'}×2]",
          possessions == [{"id": "item_1", "name": "煤油灯"},
                          {"id": "item_2", "name": "麻绳"}],
          brief(possessions))
    check("投影③ QueryAPI.self_state：名字投影与 inventory.names 一致",
          [p["name"] for p in possessions] == names,
          brief(possessions))

    check("三处投影均含两件物品（inventory / fact_sheet / self_state）",
          names == ["煤油灯", "麻绳"]
          and "煤油灯" in line and "麻绳" in line
          and [p["name"] for p in possessions] == names,
          f"sheet_line={line!r} self={brief(possessions)}")


# ============================================================
# 6. 汇总
# ============================================================
def test_summary() -> None:
    print("-- 6. 差异汇总 --")
    by_class: dict[str, int] = {}
    by_section: dict[str, int] = {}
    for item in DIFFS:
        label = classify_diff(item)
        by_class[label] = by_class.get(label, 0) + 1
        section = item["path"].split(".", 1)[0]
        by_section[section] = by_section.get(section, 0) + 1
    print(f"差异条目合计：{len(DIFFS)}")
    print("差异分类：" + " / ".join(
        f"{label} {by_class.get(label, 0)}" for label, _ in DIFF_CLASSES)
        + f" / 其他 {by_class.get('其他', 0)}")
    print("差异分布（按节）：")
    for section, count in by_section.items():
        print(f"  - {section}: {count}")

    registered = [d for d in DIFFS if d["path"].startswith("影子·已登记")]
    unregistered = [d for d in DIFFS if d["path"].startswith("影子·未登记")]
    check("汇总：已登记组核心状态 0 差异",
          core_state_paths(registered) == [],
          brief(core_state_paths(registered)))
    check("汇总：未登记组核心差异=旧拒/新造物（3 项：possessions/name/实体）",
          len(core_state_paths(unregistered)) == 3,
          brief(core_state_paths(unregistered)))
    check("汇总：核心状态差异全部落在未登记组（其余 0 差异）",
          all(d["path"].startswith("影子·未登记")
              for d in DIFFS if classify_diff(d) == "核心状态"),
          brief([d["path"] for d in DIFFS
                 if classify_diff(d) == "核心状态"]))


def main() -> int:
    print("possessions 全流程测试：")
    test_register()
    test_shadow_registered()
    test_shadow_unregistered()
    store, pc = test_switch_new_path()
    test_regression(store, pc)
    test_projection(store, pc)
    test_summary()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
