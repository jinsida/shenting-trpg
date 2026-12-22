# -*- coding: utf-8 -*-
"""mention_backfill place 准入封堵测试。


覆盖：
  1. 默认开态（PLACE_ADMISSION_ENABLED=1）且无既有同名/别名实体：
     place mention → ok=False / reason=place_admission_deferred，mention 保持
     open、零写入（不建实体 / placement / identity / place_tree 树行）；
  2. 已有同名 place 实体：仍走原幂等分支 → already_exists + resolved，不新建；
  3. 显式 PLACE_ADMISSION_ENABLED=0：保留旧直建路径（create_entity →
     placement 自身即场景 → identity → resolved），结束后恢复配置；
  4. identity 失败前置（提交器与 direct 写入口均抛错）下，默认开态仍在建
     实体前 deferred，不产生新 place、不调用 identity。

宪法依据：
  · 分工原则：place 没有 place_type 输入时不替它猜准入结果，程序只返回
    客观 reason，建点交回带 place_type 的合法路径；
  · AI 判断权保留：不预判、不兜底、不改写 mention；
  · 有序度：deferred 固定 reason、零写入、不抛异常；
  · 开关法：显式 PLACE_ADMISSION_ENABLED=0 保留旧路径，配置用后恢复。

运行：``python -X utf8 -B tests/test_mention_backfill_place_admission.py``
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from coc import (  # noqa: E402
    entity_model,
    entity_scan,
    fact_commit,
    mention_backfill,
    place_tree,
)
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
RESULT_KEYS = {"ok", "entity_id", "reason"}
# identity 条目来源按 FACT_COMMIT_ENABLED：开=fact_commit，关=backfill。
IDENTITY_SOURCE = "fact_commit" if fact_commit.enabled() else "backfill"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _seed_place(state, name: str, round_no: int = 0) -> str:
    return state.create_entity("place", {"core": {"name": name}},
                               source="seed", round_no=round_no)


def _put_mention(state, *, name: str, kind: str = "place", scene: str = "",
                 quote: str = "码头底下有间地窖。", round_no: int = 5,
                 normalized: str = "") -> int:
    """直接写一条 mention_log 条目（true log 形状），返回条目下标。"""
    state.register_type(entity_scan.MENTION_LOG_TYPE, version=1,
                        description=entity_scan.MENTION_LOG_TYPE_DESC)
    log = entity_scan.get_mention_log(state)
    log.append({
        "round": round_no,
        "name": name,
        "normalized": normalized or entity_scan.name_key(name),
        "quote": quote,
        "span": [],
        "scene": scene,
        "kind": kind,
        "status": entity_scan.MENTION_LOG_STATUS_OPEN,
    })
    state.set_data(entity_scan.MENTION_LOG_TYPE, entity_scan.MENTION_LOG_KEY,
                   log, source="test")
    return len(log) - 1


def _log_at(state, index: int) -> dict:
    log = entity_scan.get_mention_log(state)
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


def _placements(state) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for ent in state.list_entities(only_world=False):
        if not isinstance(ent, dict):
            continue
        placement = ((ent.get("data") or {}).get("placement"))
        if isinstance(placement, dict) and placement:
            out[str(ent.get("id") or "")] = placement
    return out


def _tree_rows(state) -> dict:
    raw = state.get_data(place_tree.STATE_TYPE, place_tree.PLACES_KEY, {})
    return raw if isinstance(raw, dict) else {}


def _domain_snapshot(state) -> dict:
    """领域写面快照：排除读路径的惰性类型注册（空表 / register_type 审计）。"""
    snap = state.snapshot()
    typed = {k: v for k, v in (snap.get("typed_data") or {}).items() if v}
    return {
        "entities": snap.get("entities"),
        "typed_data_nonempty": typed,
        "events": snap.get("events"),
        "tags": snap.get("tags"),
        "tag_index": snap.get("tag_index"),
        "id_counters": snap.get("id_counters"),
        "foundation_layers": snap.get("foundation_layers"),
        "round_no": snap.get("round_no"),
    }


def main() -> int:
    print("mention_backfill place 准入：")

    # ---- 0. 默认开态确实开（不靠隐藏改默认） ----
    check("PLACE_ADMISSION_ENABLED 缺省开（bool True）",
          getattr(config, "PLACE_ADMISSION_ENABLED", None) is True
          and entity_scan.place_admission_enabled() is True,
          repr(getattr(config, "PLACE_ADMISSION_ENABLED", None)))

    # ---- 1. 无既有实体：deferred / open / 无实体 / 无 placement / 无树行 ----
    state = StateStore()
    scene = _seed_place(state, "老码头")
    idx = _put_mention(state, name="地窖", kind="place", scene=scene,
                       quote="码头底下有间地窖。", round_no=5)
    before = _domain_snapshot(state)
    before_ents = len(state.list_entities(only_world=False))
    before_placements = _placements(state)
    before_tree = _tree_rows(state)
    res = mention_backfill.materialize_mention(state, idx)
    row = _log_at(state, idx)
    named = _entities_named(state, "地窖")
    check(
        "无既有实体：deferred，mention 保持 open、无实体/placement/identity/树行",
        set(res) == RESULT_KEYS and res.get("ok") is False
        and res.get("entity_id") == ""
        and res.get("reason") == "place_admission_deferred"
        and row.get("status") == entity_scan.MENTION_LOG_STATUS_OPEN
        and not row.get("entity_id")
        and not named
        and len(state.list_entities(only_world=False)) == before_ents
        and _placements(state) == before_placements
        and _tree_rows(state) == before_tree
        and _domain_snapshot(state) == before,
        f"res={res!r} row={row!r} named={named!r} "
        f"placements={_placements(state)!r} tree={_tree_rows(state)!r}",
    )

    # ---- 2. 已有同名 place：仍走幂等分支，resolved 绑定既有实体，不新建 ----
    state = StateStore()
    scene = _seed_place(state, "老码头")
    existing = _seed_place(state, "地窖")
    idx = _put_mention(state, name="地窖", kind="place", scene=scene,
                       quote="码头底下有间地窖。", round_no=5)
    before_ent = state.get_entity(existing)
    before_ents = len(state.list_entities(only_world=False))
    res = mention_backfill.materialize_mention(state, idx)
    row = _log_at(state, idx)
    check(
        "已有 place：already_exists / resolved 绑定既有 id / 不新建、不覆盖",
        set(res) == RESULT_KEYS and res.get("ok") is True
        and res.get("reason") == "already_exists"
        and res.get("entity_id") == existing
        and row.get("status") == mention_backfill.STATUS_RESOLVED
        and row.get("entity_id") == existing
        and len(state.list_entities(only_world=False)) == before_ents
        and len(_entities_named(state, "地窖")) == 1
        and state.get_entity(existing) == before_ent
        and _entries(state, existing, "identity") == []
        and _tree_rows(state) == {},
        f"res={res!r} row={row!r} existing={existing!r} ent={before_ent!r}",
    )

    # ---- 3. 显式 PLACE_ADMISSION_ENABLED=0：旧直建路径完整保留 ----
    state = StateStore()
    scene = _seed_place(state, "老码头")
    idx = _put_mention(state, name="地窖", kind="place", scene=scene,
                       quote="码头底下有间地窖。", round_no=5)
    old_admission = config.PLACE_ADMISSION_ENABLED
    config.PLACE_ADMISSION_ENABLED = False
    try:
        res = mention_backfill.materialize_mention(state, idx)
    finally:
        config.PLACE_ADMISSION_ENABLED = old_admission
    eid = res.get("entity_id", "")
    ent = state.get_entity(eid) if eid else None
    placement = entity_model.get_placement(state, eid) if eid else {}
    identity = _entries(state, eid, "identity") if eid else []
    check(
        "显式 0 旧路径：建 place(自身即场景) + identity(quote/source) + resolved",
        set(res) == RESULT_KEYS and res.get("ok") is True
        and res.get("reason") == "created" and bool(eid)
        and isinstance(ent, dict) and ent.get("type") == "place"
        and placement.get("scene_id") == eid
        and len(identity) == 1
        and identity[0].get("quote") == "码头底下有间地窖。"
        and identity[0].get("source") == IDENTITY_SOURCE
        and identity[0].get("content") == "地窖"
        and identity[0].get("round") == 5
        and _log_at(state, idx).get("status") == mention_backfill.STATUS_RESOLVED
        and _log_at(state, idx).get("entity_id") == eid
        and config.PLACE_ADMISSION_ENABLED is old_admission,
        f"res={res!r} ent={ent!r} placement={placement!r} identity={identity!r} "
        f"row={_log_at(state, idx)!r}",
    )

    # ---- 4. identity 失败前置：默认开态仍 deferred，不新 place ----
    state = StateStore()
    scene = _seed_place(state, "老码头")
    idx = _put_mention(state, name="地窖", kind="place", scene=scene,
                       quote="码头底下有间地窖。", round_no=5)
    before = _domain_snapshot(state)
    before_ents = len(state.list_entities(only_world=False))
    identity_calls: list[str] = []
    old_commit = fact_commit.commit
    old_add = entity_model.add_entry

    def _commit_boom(*_args, **_kwargs):
        identity_calls.append("commit")
        raise RuntimeError("identity-commit-boom")

    def _add_boom(*_args, **_kwargs):
        identity_calls.append("add_entry")
        raise RuntimeError("identity-add-boom")

    fact_commit.commit = _commit_boom
    entity_model.add_entry = _add_boom
    try:
        res = mention_backfill.materialize_mention(state, idx)
    finally:
        fact_commit.commit = old_commit
        entity_model.add_entry = old_add
    row = _log_at(state, idx)
    check(
        "identity 失败前置：仍 deferred、不新 place、不调 identity、零写入",
        set(res) == RESULT_KEYS and res.get("ok") is False
        and res.get("entity_id") == ""
        and res.get("reason") == "place_admission_deferred"
        and identity_calls == []
        and not _entities_named(state, "地窖")
        and len(state.list_entities(only_world=False)) == before_ents
        and _placements(state) == {}
        and _tree_rows(state) == {}
        and _domain_snapshot(state) == before
        and row.get("status") == entity_scan.MENTION_LOG_STATUS_OPEN
        and not row.get("entity_id"),
        f"res={res!r} calls={identity_calls!r} row={row!r} "
        f"named={_entities_named(state, '地窖')!r}",
    )

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
