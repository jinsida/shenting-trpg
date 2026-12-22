# -*- coding: utf-8 -*-
"""mention_backfill 附属容器边界测试。


覆盖：
  1. kind=item 且名称命中 entity_scan 共享名称边界：
     - 附属部件/容器（外套内袋/口袋/夹层…，含缝/槽/缝口/槽口/接缝/盖缝/
       沟槽/槽沿）→ reason=container_part_not_entity；
     - 编号/刻字（K-731/K-137/K、中文数字序列七/三/一）
       → reason=code_or_engraving_not_entity；
     - 属性名（痕/刻痕/细痕/三道浅痕/三道浅浅的痕/弧痕/印记…）
       → reason=item_attribute_not_entity；
     命中时均不建独立 item，mention 原记录保留、零写入；
  2. 独立物品/容器（灰石/木箱/背包/箱子/板子/缝纫机/槽钢，不在边界）
     仍正常建 item；
  3. 既有创建/场景/幂等/错误路径不破：正常 item/npc、place（仅临时切
     PLACE_ADMISSION_ENABLED=0 验证旧直建路径，不改变默认契约）、已存在同名实体、
     already_resolved、no_scene/no_quote/scene_not_place/mention_not_found，
     且 scene_not_place 的判定先于容器边界（既有错误原因顺序不变）。

宪法依据：
  · 分工原则：只有程序侧窄字面边界（entity_scan cues）拦假实体，语义判断仍在
    entity_scan 回检 AI / 父物品 detail 路径；本模块不生成内容、不判断剧情。
  · AI 判断权保留：仅命中既有 cues 的 item 名称跳过，不猜其他名称；独立容器照常。
  · 有序度：跳过分支返回固定 reason，不改状态、不抛异常，mention 保持原样。
  · 剃刀原理：只加一条复用 entity_scan 既有判定的跳过分支，不新增开关/写面；
    复用既有状态与测试口径，不引入新状态类型。
  · 开关法：不改 MENTION_BACKFILL 默认、不接主链；仅 materialize 行为收窄。

运行：``python -X utf8 -B tests/test_mention_backfill_container_boundary.py``
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import entity_model, entity_scan, fact_commit, mention_backfill  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
import config  # noqa: E402

ES = entity_scan
RESULTS: list[tuple[str, bool, str]] = []
RESULT_KEYS = {"ok", "entity_id", "reason"}
IDENTITY_SOURCE = "fact_commit" if fact_commit.enabled() else "backfill"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _seed_place(state, name: str = "树林", round_no: int = 0) -> str:
    return state.create_entity("place", {"core": {"name": name}},
                               source="seed", round_no=round_no)


def _put_mention(state, *, name: str, kind: str = "item", scene: str = "",
                 quote: str = "你把手伸进外套内袋。", round_no: int = 1) -> int:
    """直接写一条 mention_log 条目（true log 形状），返回条目下标。"""
    state.register_type(ES.MENTION_LOG_TYPE, version=1,
                        description=ES.MENTION_LOG_TYPE_DESC)
    log = ES.get_mention_log(state)
    log.append({
        "round": round_no,
        "name": name,
        "normalized": ES.name_key(name),
        "quote": quote,
        "span": [],
        "scene": scene,
        "kind": kind,
        "status": ES.MENTION_LOG_STATUS_OPEN,
    })
    state.set_data(ES.MENTION_LOG_TYPE, ES.MENTION_LOG_KEY, log, source="test")
    return len(log) - 1


def _item(state, name: str, scene_id: str) -> str:
    eid = state.create_entity("item", {"core": {"name": name}},
                              source="seed", round_no=0)
    entity_model.set_placement(state, eid, scene_id=scene_id,
                               importance="minor")
    return eid


def _log_at(state, index: int) -> dict:
    log = ES.get_mention_log(state)
    return log[index] if 0 <= index < len(log) else {}


def _entities_named(state, name: str) -> list[dict]:
    out = []
    for ent in state.list_entities(only_world=False):
        if not isinstance(ent, dict):
            continue
        core = ((ent.get("data") or {}).get("core") or {})
        if core.get("name") == name:
            out.append(ent)
    return out


def _entries(state, eid: str, kind: str = "") -> list[dict]:
    rows = entity_model.list_entries(state, eid)
    if kind:
        return [r for r in rows if r.get("kind") == kind]
    return rows


def main() -> int:
    print("mention_backfill 附属容器边界：")

    # ---- 1. 附属容器/部件：不建 item，返回明确 reason，mention 原记录保留 ----
    for name in ("外套内袋", "内袋", "口袋", "夹层", "暗袋", "袖口"):
        state = StateStore()
        scene = _seed_place(state)
        idx = _put_mention(state, name=name, kind="item", scene=scene,
                           quote=f"铜牌在外套{name}里。")
        before_snap = state.snapshot()
        before_n = len(state.list_entities(only_world=False))
        res = mention_backfill.materialize_mention(state, idx)
        row = _log_at(state, idx)
        check(
            f"附属部件「{name}」：不建 item / reason=container_part_not_entity / 零写入",
            set(res) == RESULT_KEYS
            and res.get("ok") is False
            and res.get("entity_id") == ""
            and res.get("reason") == "container_part_not_entity"
            and state.snapshot() == before_snap
            and len(state.list_entities(only_world=False)) == before_n
            and row.get("status") == ES.MENTION_LOG_STATUS_OPEN
            and not row.get("entity_id")
            and not _entities_named(state, name)
            and ES._is_item_part_or_container_name(name),
            f"res={res!r} row={row!r} named={_entities_named(state, name)!r}",
        )

    # ---- 1b. 编号/刻字（含单字母/中文数字）、部件（缝/槽）、属性名：
    #          不建 item，返回明确 reason，零写入 ----
    for name, expected_reason in (
        ("K-731", "code_or_engraving_not_entity"),
        ("K-137", "code_or_engraving_not_entity"),
        ("K", "code_or_engraving_not_entity"),
        ("x", "code_or_engraving_not_entity"),
        ("七", "code_or_engraving_not_entity"),
        ("三", "code_or_engraving_not_entity"),
        ("一", "code_or_engraving_not_entity"),
        ("七三一", "code_or_engraving_not_entity"),
        ("缝", "container_part_not_entity"),
        ("槽", "container_part_not_entity"),
        ("缝口", "container_part_not_entity"),
        ("槽口", "container_part_not_entity"),
        ("接缝", "container_part_not_entity"),
        ("盖缝", "container_part_not_entity"),
        ("沟槽", "container_part_not_entity"),
        ("槽沿", "container_part_not_entity"),
        ("痕", "item_attribute_not_entity"),
        ("刻痕", "item_attribute_not_entity"),
        ("细痕", "item_attribute_not_entity"),
        ("三道浅痕", "item_attribute_not_entity"),
        ("三道浅浅的痕", "item_attribute_not_entity"),
        ("弧痕", "item_attribute_not_entity"),
        ("印记", "item_attribute_not_entity"),
        ("断痕", "item_attribute_not_entity"),
    ):
        state = StateStore()
        scene = _seed_place(state)
        idx = _put_mention(state, name=name, kind="item", scene=scene,
                           quote=f"铜牌上刻着{name}。")
        before_snap = state.snapshot()
        before_n = len(state.list_entities(only_world=False))
        res = mention_backfill.materialize_mention(state, idx)
        row = _log_at(state, idx)
        check(
            f"编号/属性「{name}」：不建 item / reason={expected_reason} / 零写入",
            set(res) == RESULT_KEYS
            and res.get("ok") is False
            and res.get("entity_id") == ""
            and res.get("reason") == expected_reason
            and ES.item_name_boundary_reason(name) == expected_reason
            and state.snapshot() == before_snap
            and len(state.list_entities(only_world=False)) == before_n
            and row.get("status") == ES.MENTION_LOG_STATUS_OPEN
            and not row.get("entity_id")
            and not _entities_named(state, name),
            f"res={res!r} row={row!r} named={_entities_named(state, name)!r} "
            f"boundary={ES.item_name_boundary_reason(name)!r}",
        )

    # ---- 2. 独立物品/容器（不在边界）：仍正常建 item ----
    for name in ("灰石", "木箱", "背包", "箱子", "板子", "缝纫机", "槽钢"):
        state = StateStore()
        scene = _seed_place(state)
        quote = f"你在角落里发现一只{name}。"
        idx = _put_mention(state, name=name, kind="item", scene=scene,
                           quote=quote, round_no=4)
        res = mention_backfill.materialize_mention(state, idx)
        eid = res.get("entity_id", "")
        ent = state.get_entity(eid) if eid else None
        placement = entity_model.get_placement(state, eid) if eid else {}
        identity = _entries(state, eid, "identity") if eid else []
        row = _log_at(state, idx)
        check(
            f"独立物品/容器「{name}」：仍建 item + 场景 + identity + mention resolved",
            set(res) == RESULT_KEYS
            and res.get("ok") is True
            and res.get("reason") == "created"
            and bool(eid)
            and isinstance(ent, dict)
            and ent.get("type") == "item"
            and ((ent.get("data") or {}).get("core") or {}).get("name") == name
            and placement.get("scene_id") == scene
            and len(identity) == 1
            and identity[0].get("quote") == quote
            and identity[0].get("source") == IDENTITY_SOURCE
            and row.get("status") == mention_backfill.STATUS_RESOLVED
            and row.get("entity_id") == eid
            and not ES.item_name_boundary_reason(name),
            f"res={res!r} ent={ent!r} placement={placement!r} "
            f"identity={identity!r} row={row!r}",
        )

    # ---- 3. 既有创建路径：普通 item / place / npc 不受影响 ----
    state = StateStore()
    scene = _seed_place(state)
    idx_item = _put_mention(state, name="抽屉", kind="item", scene=scene,
                            quote="写字台下有个抽屉。", round_no=12)
    res_item = mention_backfill.materialize_mention(state, idx_item)
    eid_item = res_item.get("entity_id", "")
    ent_item = state.get_entity(eid_item) if eid_item else None
    placement_item = entity_model.get_placement(state, eid_item) if eid_item else {}
    check(
        "既有 item 创建：抽屉照常建 item + 场景 + resolved",
        res_item.get("ok") is True and res_item.get("reason") == "created"
        and isinstance(ent_item, dict) and ent_item.get("type") == "item"
        and placement_item.get("scene_id") == scene
        and _log_at(state, idx_item).get("status") == mention_backfill.STATUS_RESOLVED
        and _log_at(state, idx_item).get("entity_id") == eid_item,
        f"res={res_item!r} ent={ent_item!r} placement={placement_item!r}",
    )

    first = mention_backfill.materialize_mention(state, idx_item)
    second = mention_backfill.materialize_mention(state, idx_item)
    n_after_item = len(state.list_entities(only_world=False))
    check(
        "既有幂等：已 resolved 二次调用 already_resolved、同一 entity_id、不重复建",
        first.get("ok") is True and first.get("reason") == "already_resolved"
        and second.get("ok") is True
        and second.get("reason") == "already_resolved"
        and first.get("entity_id") == eid_item
        and second.get("entity_id") == eid_item
        and len(_entities_named(state, "抽屉")) == 1
        and n_after_item == len(state.list_entities(only_world=False)),
        f"first={first!r} second={second!r}",
    )

    idx_place = _put_mention(state, name="地窖", kind="place", scene=scene,
                             quote="码头底下有间地窖。", round_no=5)
    # place 旁证：仅本次临时切显式 0 走旧直建路径，结束后恢复默认开态。
    old_admission = config.PLACE_ADMISSION_ENABLED
    config.PLACE_ADMISSION_ENABLED = False
    try:
        res_place = mention_backfill.materialize_mention(state, idx_place)
    finally:
        config.PLACE_ADMISSION_ENABLED = old_admission
    ent_place = state.get_entity(res_place.get("entity_id", ""))
    idx_npc = _put_mention(state, name="老周", kind="npc", scene=scene,
                           quote="老周站在码头边。", round_no=5)
    res_npc = mention_backfill.materialize_mention(state, idx_npc)
    ent_npc = state.get_entity(res_npc.get("entity_id", ""))
    check(
        "既有 place / npc 创建：不受容器边界影响",
        res_place.get("ok") is True and res_place.get("reason") == "created"
        and isinstance(ent_place, dict) and ent_place.get("type") == "place"
        and res_npc.get("ok") is True and res_npc.get("reason") == "created"
        and isinstance(ent_npc, dict) and ent_npc.get("type") == "npc",
        f"place={res_place!r} ent={ent_place!r} "
        f"npc={res_npc!r} ent={ent_npc!r}",
    )

    # kind 限定：非 item 的同名 mention 不走该跳过分支。
    state_kind = StateStore()
    scene_kind = _seed_place(state_kind)
    idx_kind = _put_mention(state_kind, name="口袋", kind="place",
                            scene=scene_kind, quote="口袋是一片空地。")
    # place 旁证：仅本次临时切显式 0 走旧直建路径，结束后恢复默认开态。
    old_admission = config.PLACE_ADMISSION_ENABLED
    config.PLACE_ADMISSION_ENABLED = False
    try:
        res_kind = mention_backfill.materialize_mention(state_kind, idx_kind)
    finally:
        config.PLACE_ADMISSION_ENABLED = old_admission
    ent_kind = state_kind.get_entity(res_kind.get("entity_id", ""))
    check(
        "kind 限定：kind=place 的「口袋」仍按 place 建（只在 item 生效）",
        res_kind.get("ok") is True and res_kind.get("reason") == "created"
        and isinstance(ent_kind, dict) and ent_kind.get("type") == "place",
        f"res={res_kind!r} ent={ent_kind!r}",
    )

    # ---- 4. 既有错误路径：不改 reason 顺序/语义 ----
    state = StateStore()
    scene = _seed_place(state)
    existing = _item(state, "铜牌", scene)
    idx_exists = _put_mention(state, name="铜牌", kind="item", scene=scene,
                              quote="你捡起铜牌。")
    res_exists = mention_backfill.materialize_mention(state, idx_exists)
    check(
        "既有已有同名实体：already_exists，不重复建/不覆盖",
        res_exists.get("ok") is True
        and res_exists.get("reason") == "already_exists"
        and res_exists.get("entity_id") == existing
        and len(_entities_named(state, "铜牌")) == 1,
        f"res={res_exists!r} existing={existing!r}",
    )

    idx_no_scene = _put_mention(state, name="抽屉", kind="item", scene="",
                                quote="写字台下有个抽屉。")
    res_no_scene = mention_backfill.materialize_mention(state, idx_no_scene)
    check(
        "既有错误路径：无场景 → no_scene，不改 mention",
        res_no_scene.get("ok") is False
        and res_no_scene.get("reason") == "no_scene"
        and _log_at(state, idx_no_scene).get("status") == ES.MENTION_LOG_STATUS_OPEN,
        f"res={res_no_scene!r}",
    )

    not_place = _item(state, "木箱", scene)
    idx_not_place = _put_mention(state, name="夹层", kind="item",
                                 scene=not_place, quote="木箱有个夹层。")
    res_not_place = mention_backfill.materialize_mention(state, idx_not_place)
    check(
        "既有错误路径：夹层 + 非 place 场景 → 仍是 scene_not_place（边界在后）",
        res_not_place.get("ok") is False
        and res_not_place.get("reason") == "scene_not_place"
        and _log_at(state, idx_not_place).get("status") == ES.MENTION_LOG_STATUS_OPEN
        and not _entities_named(state, "夹层"),
        f"res={res_not_place!r}",
    )

    idx_no_quote = _put_mention(state, name="抽屉", kind="item", scene=scene,
                                quote="   ")
    res_no_quote = mention_backfill.materialize_mention(state, idx_no_quote)
    check(
        "既有错误路径：无 quote → no_quote，不改 mention",
        res_no_quote.get("ok") is False
        and res_no_quote.get("reason") == "no_quote"
        and _log_at(state, idx_no_quote).get("status") == ES.MENTION_LOG_STATUS_OPEN,
        f"res={res_no_quote!r}",
    )

    res_missing = mention_backfill.materialize_mention(state, 99)
    check(
        "既有错误路径：mention 缺失 → mention_not_found（不抛）",
        res_missing.get("ok") is False
        and res_missing.get("reason") == "mention_not_found",
        f"res={res_missing!r}",
    )

    # ---- 汇总 ----
    failed = [r for r in RESULTS if not r[1]]
    print(f"mention_backfill 附属容器边界 · passed={len(RESULTS) - len(failed)} "
          f"/ total={len(RESULTS)}")
    if failed:
        for name, _ok, detail in failed:
            print(f"  [FAILED] {name} | {detail}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
