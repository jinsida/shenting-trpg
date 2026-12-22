# -*- coding: utf-8 -*-
"""事实清单「状态」行投影测试
==========================================

条件布尔标记（``coc/conditions.py``）已有；本次只接事实清单的**只读投影**：

  1. 有 ``pc.core.conditions`` → 事实块多一行「状态：name、name」；
  2. 无 conditions / 空表 / 无 PC → 不注该行（跳行，不写空串）；
  3. 条件名保序、去重（同名只留首次出现；两端空白规整）；
  4. 行位置固定在随身行（新头「随身」/ 旧头「物品」）之后，是事实块最后一行；
  5. 其它行不变：时间 / 地点 / 身边 / 场景物品 / 随身 逐字与无条件下一致；
     HP / MP / SAN 等资源不进事实清单、数值读写前后不变；
  6. 只读：build_fact_sheet 不改状态（快照逐项相等、审计条数不增、轮次不变）。

运行：``python -X utf8 -B tests/test_condition_projection.py``
只依赖 engine.state_store（造状态）+ engine.narrative.fact_sheet；
不装配引擎、不接规则、不跑 30、不联网、不写存档/日志、不碰 8000。

边界（不做）：
  · 不做条件规则 / 持续时间 / 叠加（条件只有布尔存在）；
  · 不接提示词 / game_loop / 事实核查器（本刀只投影，不判语义）；
  · 不跑 30、不打包、不碰 8000。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
from engine.narrative.fact_sheet import build_fact_sheet  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
STATUS_LABEL = "状态："
ITEM_LABELS = ("物品：", "随身：")
HEADER = "【此刻】\n随身所列即全部可用物品。"
HEADER_LEGACY = "【事实清单·以本表为准】\n本表所列物品即全部可用物品。"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))


# ------------------------------------------------------------
# 造状态（只走 StateStore 既有写口；不装配引擎）
# ------------------------------------------------------------
def make_state(*, conditions=None, possessions=("旧怀表",), with_pc: bool = True):
    """小世界：clock + place + 身边 NPC + 场景物品 + PC（可带 conditions）。

    conditions=None → PC core 里不出现 conditions 键（旧档兼容形态）；
    显式传 list → 原样写进 core.conditions（可造重名/坏形态）。
    """
    state = StateStore()
    state.register_type("clock")
    state.set_data("clock", "now", {"day": 1, "slot": "夜晚", "place": "六号房"})
    place = state.create_entity("place", {"core": {"name": "六号房"}})
    state.create_entity(
        "npc", {"core": {"name": "老板娘"},
                "placement": {"scene_id": place}})
    state.register_type("npc_location")
    state.set_data("npc_location", "locations", {})
    state.create_entity(
        "item", {"core": {"name": "铜钥匙"}, "placement": {"scene_id": place}})
    pc_id = None
    if with_pc:
        core = {"name": "林远", "hp": 10, "hp_max": 12, "mp": 6, "san": 55,
                "possessions": list(possessions)}
        if conditions is not None:
            core["conditions"] = conditions
        pc_id = state.create_entity("pc", {"core": core})
    return state, pc_id


def body_lines(text: str) -> list[str]:
    """事实块正文行（去掉头两行；头行由 fact_sheet_header 固定）。"""
    return str(text or "").splitlines()[2:]


def build(state: StateStore, *, legacy=None) -> str:
    """按指定头开关构建事实块（legacy=None → 沿用当前 config 值）。"""
    old = bool(getattr(config, "FACT_SHEET_LEGACY_HEADER", False))
    try:
        if legacy is not None:
            config.FACT_SHEET_LEGACY_HEADER = legacy
        return build_fact_sheet(state)
    finally:
        config.FACT_SHEET_LEGACY_HEADER = old


def status_lines(text: str) -> list[str]:
    return [ln for ln in body_lines(text) if ln.startswith(STATUS_LABEL)]


def item_lines(text: str) -> list[str]:
    return [ln for ln in body_lines(text) if ln.startswith(ITEM_LABELS)]


def core_of(state: StateStore, pc_id: str) -> dict:
    return state.get_entity(pc_id)["data"]["core"]


# ============================================================
# 1. 有条件 → 状态行（随身行后）
# ============================================================
def test_with_conditions() -> None:
    state, _pc = make_state(conditions=[
        {"name": "流血", "source": "injury", "added_at": 1.0, "round": 6},
        {"name": "中毒", "source": "event_apply", "added_at": 2.0, "round": 7},
    ])
    text = build(state, legacy=False)
    body = body_lines(text)
    status = status_lines(text)

    check("有 conditions → 注「状态：流血、中毒」（保序）",
          status == ["状态：流血、中毒"], str(status))
    check("状态行只注一次", len(status) == 1, text)
    check("状态行固定紧跟随身行之后（新分组：随身行→【玩家状态】→状态行）",
          body.index("【玩家状态】") == body.index(item_lines(text)[0]) + 1
          and body.index(status[0]) == body.index("【玩家状态】") + 1,
          str(body))
    check("状态行是事实块最后一行", body[-1] == "状态：流血、中毒", str(body[-1:]))
    check("头两行不变（新头）", text.startswith(HEADER + "\n"), repr(text[:40]))
    check("随身行照常（旧怀表）", item_lines(text) == ["随身：旧怀表"],
          str(item_lines(text)))
    check("时间/地点/身边/场景物品行照常（分组标题下逐字不变）",
          body[0].startswith("时间：")
          and "【当前场景】" in body and "地点：六号房" in body
          and body.index("【当前场景】") < body.index("地点：六号房")
          and "【场景包含】" in body
          and body.index("【场景包含】") < body.index("身边：老板娘")
          and body.index("身边：老板娘") < body.index("场景物品：铜钥匙"),
          str(body[:10]))


# ============================================================
# 2. 无条件 → 不注状态行
# ============================================================
def test_without_conditions() -> None:
    # 2.1 旧档：core 里没有 conditions 键
    state, _pc = make_state(conditions=None)
    text = build(state, legacy=False)
    check("无 conditions 键 → 不注状态行", not status_lines(text), text)
    check("无 conditions 键 → 随身行照常",
          item_lines(text) == ["随身：旧怀表"], str(item_lines(text)))

    # 2.2 显式空表
    state, _pc = make_state(conditions=[])
    text = build(state, legacy=False)
    check("conditions=[] → 不注状态行", not status_lines(text), text)
    check("conditions=[] → 事实块不因此为空", bool(text.strip()), repr(text))

    # 2.3 无 PC（conditions 挂在 PC 上；无 PC 就不可能有状态行）
    state, _pc = make_state(conditions=None, with_pc=False)
    text = build(state, legacy=False)
    check("无 PC → 不注状态行", not status_lines(text), text)
    check("无 PC → 也不注随身行", not item_lines(text), text)
    check("无 PC → 时间/地点行照常",
          body_lines(text)[0].startswith("时间：") and "地点：六号房" in text, text)


# ============================================================
# 3. 条件名保序 / 去重 / 坏形态
# ============================================================
def test_order_and_dedup() -> None:
    state, _pc = make_state(conditions=[
        {"name": "流血"},
        {"name": "中毒"},
        {"name": " 流血 "},     # 空白规整后重名 → 去重
        {"name": "中毒"},       # 重名 → 去重
        {"name": "   "},        # 空名 → 跳过
        {},                     # 无 name → 跳过
        "junk",                 # 非 dict → 跳过
        {"name": "骨折"},
        {"name": "中毒"},       # 再次重名 → 去重
    ])
    status = status_lines(build_fact_sheet(state))

    check("条件名保序（首次出现序）",
          status == ["状态：流血、中毒、骨折"], str(status))
    check("同名只留一条（去重）", status[0].count("中毒") == 1, status[0])
    check("名字两端空白被规整", " 流血" not in status[0], status[0])
    check("空名 / 非 dict 记录被跳过", "、、" not in status[0] and "junk" not in status[0],
          status[0])

    # 坏形态：conditions 不是 list → 按没有处理（不抛新异常）
    state, _pc = make_state(conditions=None)
    state.update_entity(_pc, {"core": {"conditions": "中毒"}}, source="test")
    text = build_fact_sheet(state)
    check("conditions 非 list（坏形态）→ 不注状态行且不抛异常",
          not status_lines(text), text)


# ============================================================
# 4. 其它行不变（时间/地点/身边/场景物品/随身；HP/MP/SAN 不进清单）
# ============================================================
def test_other_lines_unchanged() -> None:
    plain_state, _ = make_state(conditions=None)
    cond_state, _ = make_state(conditions=[
        {"name": "流血"}, {"name": "中毒"}])

    plain = build_fact_sheet(plain_state)
    with_cond = build_fact_sheet(cond_state)
    plain_body = body_lines(plain)
    cond_body = body_lines(with_cond)

    check("有/无条件下其它行逐字一致（仅多出玩家状态组）",
          cond_body == plain_body + ["【玩家状态】", "状态：流血、中毒"],
          str(cond_body) + " || " + str(plain_body))
    check("去掉玩家状态组后两块完全相等",
          [ln for ln in cond_body
           if not ln.startswith(STATUS_LABEL) and ln != "【玩家状态】"]
          == plain_body)
    check("随身行不变（不是条件行）",
          item_lines(with_cond) == item_lines(plain), str(item_lines(with_cond)))
    check("HP/MP/SAN 不进事实清单",
          not any(mark in with_cond for mark in ("HP", "MP", "SAN")), with_cond)

    # 资源数值：本投影只读 core.conditions，不碰 hp/mp/san
    state, pc_id = make_state(conditions=[{"name": "流血"}])
    before = {k: core_of(state, pc_id)[k] for k in ("hp", "hp_max", "mp", "san")}
    build_fact_sheet(state)
    after = {k: core_of(state, pc_id)[k] for k in ("hp", "hp_max", "mp", "san")}
    check("HP/MP/SAN 数值前后不变", after == before, str(after))
    check("conditions 原记录不被改写",
          core_of(state, pc_id)["conditions"] == [{"name": "流血"}],
          str(core_of(state, pc_id)["conditions"]))


# ============================================================
# 5. 只读：build_fact_sheet 不改状态
# ============================================================
def test_readonly() -> None:
    state, pc_id = make_state(conditions=[
        {"name": "流血", "source": "injury", "added_at": 1.0, "round": 6},
        {"name": "中毒", "source": "event_apply", "added_at": 2.0, "round": 7},
    ])
    snap_before = state.snapshot()
    round_before = state.get_round()
    audit_before = len(snap_before["audit"])

    first = build_fact_sheet(state)
    second = build_fact_sheet(state)
    snap_after = state.snapshot()

    check("无写：两次调用输出一致", first == second, first)
    check("无写：StateStore 快照逐项相等", snap_after == snap_before)
    check("无写：审计条数不增、轮次不变",
          len(snap_after["audit"]) == audit_before
          and state.get_round() == round_before)
    check("无写：条件记录四键原样保留",
          core_of(state, pc_id)["conditions"][0]
          == {"name": "流血", "source": "injury", "added_at": 1.0, "round": 6},
          str(core_of(state, pc_id)["conditions"]))


# ============================================================
# 6. 旧头开关：状态行仍跟在「物品」行后
# ============================================================
def test_legacy_header_position() -> None:
    state, _pc = make_state(conditions=[{"name": "流血"}])
    text = build(state, legacy=True)

    body = body_lines(text)
    check("旧头逐字不变", text.startswith(HEADER_LEGACY + "\n"), repr(text[:40]))
    check("旧头行标签为「物品」", item_lines(text) == ["物品：旧怀表"],
          str(item_lines(text)))
    check("旧头下状态组紧跟「物品」行（物品行→【玩家状态】→状态行）",
          status_lines(text) == ["状态：流血"]
          and body.index("【玩家状态】") == body.index("物品：旧怀表") + 1
          and body.index("状态：流血") == body.index("【玩家状态】") + 1,
          str(body))


def main() -> int:
    print("事实清单「状态」行投影测试：")
    test_with_conditions()
    test_without_conditions()
    test_order_and_dedup()
    test_other_lines_unchanged()
    test_readonly()
    test_legacy_header_position()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("结果：%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
