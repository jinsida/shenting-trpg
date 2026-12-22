# -*- coding: utf-8 -*-
"""mention materialize 测试。

  1. item / npc 建实体 + set_placement 场景 + identity quote + source=backfill；
     place 默认开态 deferred（不直建、mention 保持 open；显式 0 旧路径见
     test_mention_backfill_place_admission.py）；
  2. 调用 entity_scan._backfill_evidence；
  3. unknown / org 不建实体（unresolved_kind）；
  4. 已 resolved / 已有同名实体 → 幂等返回，不重复建、不覆盖；
  5. 无场景 / 场景未注册 / 场景不是 place / 无 quote → 拒绝且不改状态；
  6. 定位：下标 / normalized / 缺失 / 多条歧义；
  7. 不 import main / KP（源码 AST + 运行期）。

运行：``python -X utf8 -B tests/test_mention_backfill.py``
"""
from __future__ import annotations

import ast
import inspect
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import entity_model, entity_scan, fact_commit, mention_backfill  # noqa: E402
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


def _put_mention(state, *, name: str, kind: str = "item", scene: str = "",
                 quote: str = "写字台下有个抽屉。", round_no: int = 1,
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


def _item(state, name: str, scene_id: str) -> str:
    eid = state.create_entity("item", {"core": {"name": name}},
                              source="seed", round_no=0)
    entity_model.set_placement(state, eid, scene_id=scene_id,
                               importance="minor")
    return eid


def _log_at(state, index: int) -> dict:
    log = entity_scan.get_mention_log(state)
    return log[index] if 0 <= index < len(log) else {}


def _entries(state, eid: str, kind: str = "") -> list[dict]:
    rows = entity_model.list_entries(state, eid)
    if kind:
        return [r for r in rows if r.get("kind") == kind]
    return rows


def _imported_top_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def main() -> int:
    print("mention materialize：")

    # ---- 0. 签名 / 常量 ----
    sig = inspect.signature(mention_backfill.materialize_mention)
    check("签名 materialize_mention(state, mention_id, round_no=None)",
          list(sig.parameters) == ["state", "mention_id", "round_no"]
          and sig.parameters["round_no"].default is None,
          f"params={list(sig.parameters)!r}")
    check("常量 SOURCE=backfill / KIND_TO_ETYPE(item/place/npc)",
          mention_backfill.SOURCE == "backfill"
          and mention_backfill.KIND_TO_ETYPE.get("item") == "item"
          and mention_backfill.KIND_TO_ETYPE.get("place") == "place"
          and mention_backfill.KIND_TO_ETYPE.get("npc") == "npc",
          f"source={mention_backfill.SOURCE!r} "
          f"map={mention_backfill.KIND_TO_ETYPE!r}")

    # ---- 1. item：建实体 + 场景 + identity quote + source=backfill + 调 _backfill_evidence ----
    state = StateStore()
    scene = _seed_place(state, "书房")
    quote = "写字台下有个抽屉。"
    idx = _put_mention(state, name="抽屉", kind="item", scene=scene,
                       quote=quote, round_no=12)
    calls: list[dict] = []
    orig_backfill = entity_scan._backfill_evidence

    def _spy_backfill(state_, entity_id, mention, narrative, place_id,
                      round_no, report=None):
        calls.append({"entity_id": entity_id, "mention": mention,
                      "narrative": narrative, "place_id": place_id,
                      "round": round_no})
        return orig_backfill(state_, entity_id, mention, narrative,
                             place_id, round_no, report)

    entity_scan._backfill_evidence = _spy_backfill
    try:
        res = mention_backfill.materialize_mention(state, idx)
    finally:
        entity_scan._backfill_evidence = orig_backfill
    eid = res.get("entity_id", "")
    ent = state.get_entity(eid) if eid else None
    placement = entity_model.get_placement(state, eid) if eid else {}
    identity = _entries(state, eid, "identity") if eid else []
    row = _log_at(state, idx)
    check("item：返回 {ok, entity_id, reason} 且 ok/created",
          set(res) == RESULT_KEYS and res.get("ok") is True
          and res.get("reason") == "created" and bool(eid),
          f"res={res!r}")
    check("item：建 item 实体（core.name=提及名）",
          isinstance(ent, dict) and ent.get("type") == "item"
          and ((ent.get("data") or {}).get("core") or {}).get("name") == "抽屉",
          f"ent={ent!r}")
    check("item：set_placement 落 mention.scene",
          placement.get("scene_id") == scene,
          f"placement={placement!r} scene={scene!r}")
    check("item：identity 条目 quote=mention.quote / source=按开关(fact_commit/backfill) / round=mention.round",
          len(identity) == 1 and identity[0].get("quote") == quote
          and identity[0].get("source") == IDENTITY_SOURCE
          and identity[0].get("round") == 12
          and identity[0].get("content") == "抽屉",
          f"identity={identity!r}")
    check("item：调用 _backfill_evidence（实体 id / mention / quote / scene / round）",
          len(calls) == 1 and calls[0].get("entity_id") == eid
          and calls[0].get("mention") == "抽屉"
          and calls[0].get("narrative") == quote
          and calls[0].get("place_id") == scene
          and calls[0].get("round") == 12,
          f"calls={calls!r}")
    check("item：mention status=resolved + entity_id 写回",
          row.get("status") == "resolved" and row.get("entity_id") == eid,
          f"row={row!r}")

    # ---- 2. place：默认开态 → 不直建（deferred），mention 保持 open ----
    state = StateStore()
    scene = _seed_place(state, "老码头")
    idx = _put_mention(state, name="地窖", kind="place", scene=scene,
                       quote="码头底下有间地窖。", round_no=5)
    before_row = _log_at(state, idx)
    before_n = len(state.list_entities(only_world=False))
    res = mention_backfill.materialize_mention(state, idx)
    row = _log_at(state, idx)
    named = [e for e in state.list_entities(only_world=False)
             if isinstance(e, dict)
             and (((e.get("data") or {}).get("core") or {}).get("name")
                  == "地窖")]
    check("place 默认开态：deferred，不建实体/placement/identity，mention 保持 open",
          set(res) == RESULT_KEYS and res.get("ok") is False
          and res.get("entity_id") == ""
          and res.get("reason") == "place_admission_deferred"
          and len(state.list_entities(only_world=False)) == before_n
          and not named
          and row == before_row
          and row.get("status") == "open" and not row.get("entity_id"),
          f"res={res!r} named={named!r} row={row!r}")

    # ---- 3. npc：kind=npc 建 npc；扫描器 person 也归 npc ----
    state = StateStore()
    scene = _seed_place(state, "码头")
    idx = _put_mention(state, name="老周", kind="npc", scene=scene,
                       quote="老周站在码头边。", round_no=2)
    res = mention_backfill.materialize_mention(state, idx)
    eid = res.get("entity_id", "")
    ent = state.get_entity(eid) if eid else None
    placement = entity_model.get_placement(state, eid) if eid else {}
    identity = _entries(state, eid, "identity") if eid else []
    check("npc：建 npc 实体 + 场景 + identity(quote/source)",
          res.get("ok") is True and res.get("reason") == "created"
          and isinstance(ent, dict) and ent.get("type") == "npc"
          and placement.get("scene_id") == scene
          and len(identity) == 1
          and identity[0].get("quote") == "老周站在码头边。"
          and identity[0].get("source") == IDENTITY_SOURCE
          and _log_at(state, idx).get("status") == "resolved",
          f"res={res!r} ent={ent!r} placement={placement!r} "
          f"identity={identity!r}")
    idx2 = _put_mention(state, name="阿明", kind="person", scene=scene,
                        quote="阿明也在码头。", round_no=2)
    res2 = mention_backfill.materialize_mention(state, idx2)
    ent2 = state.get_entity(res2.get("entity_id", ""))
    check("npc：扫描器 kind=person 归 npc（真实 mention_log 口径）",
          res2.get("ok") is True
          and isinstance(ent2, dict) and ent2.get("type") == "npc",
          f"res2={res2!r} ent2={ent2!r}")

    # ---- 4. unknown / org：不建实体，返回 unresolved_kind ----
    state = StateStore()
    scene = _seed_place(state, "码头")
    idx_u = _put_mention(state, name="迷雾", kind="unknown", scene=scene,
                         quote="码头笼罩着迷雾。")
    idx_o = _put_mention(state, name="船帮", kind="org", scene=scene,
                         quote="船帮管着码头。")
    before = state.snapshot()
    before_n = len(state.list_entities(only_world=False))
    res_u = mention_backfill.materialize_mention(state, idx_u)
    res_o = mention_backfill.materialize_mention(state, idx_o)
    after_n = len(state.list_entities(only_world=False))
    check("unknown：不建实体，reason=unresolved_kind",
          set(res_u) == RESULT_KEYS and res_u.get("ok") is False
          and res_u.get("entity_id") == ""
          and res_u.get("reason") == "unresolved_kind"
          and after_n == before_n,
          f"res={res_u!r} before_n={before_n} after_n={after_n}")
    check("org：同样不建实体（unresolved_kind），mention 不改",
          res_o.get("ok") is False
          and res_o.get("reason") == "unresolved_kind"
          and _log_at(state, idx_u).get("status") == "open"
          and _log_at(state, idx_o).get("status") == "open"
          and before == state.snapshot(),
          f"res_o={res_o!r} snapshot_equal={before == state.snapshot()}")

    # ---- 5. 幂等：同 mention 第二次调用返回同一实体、不重复建 ----
    state = StateStore()
    scene = _seed_place(state, "书房")
    idx = _put_mention(state, name="抽屉", kind="item", scene=scene,
                       quote="写字台下有个抽屉。", round_no=7)
    first = mention_backfill.materialize_mention(state, idx)
    n_after_first = len(state.list_entities(only_world=False))
    second = mention_backfill.materialize_mention(state, idx)
    third = mention_backfill.materialize_mention(state, "抽屉")
    n_after = len(state.list_entities(only_world=False))
    identity = _entries(state, first.get("entity_id", ""), "identity")
    check("幂等：已 resolved → already_resolved，同一 entity_id，不重复建",
          first.get("ok") is True and second.get("ok") is True
          and second.get("reason") == "already_resolved"
          and second.get("entity_id") == first.get("entity_id")
          and third.get("ok") is True
          and third.get("reason") == "already_resolved"
          and third.get("entity_id") == first.get("entity_id")
          and n_after == n_after_first == 2
          and len(identity) == 1,
          f"first={first!r} second={second!r} third={third!r} "
          f"n_first={n_after_first} n_after={n_after} identity_n={len(identity)}")

    # ---- 5b. 已存在同名实体 → 幂等返回，不覆盖已有实体、不重复建 ----
    state = StateStore()
    scene = _seed_place(state, "书房")
    existing = _item(state, "抽屉", scene)
    idx = _put_mention(state, name="抽屉", kind="item", scene=scene,
                       quote="写字台下有个抽屉。")
    before_ent = state.get_entity(existing)
    res = mention_backfill.materialize_mention(state, idx)
    check("已有同名实体：already_exists，返回已有 id，不新增实体/identity",
          res.get("ok") is True and res.get("reason") == "already_exists"
          and res.get("entity_id") == existing
          and len(state.list_entities(only_world=False)) == 2
          and _entries(state, existing, "identity") == []
          and state.get_entity(existing) == before_ent
          and _log_at(state, idx).get("status") == "resolved"
          and _log_at(state, idx).get("entity_id") == existing,
          f"res={res!r} existing={existing!r} "
          f"ents={len(state.list_entities(only_world=False))} "
          f"row={_log_at(state, idx)!r}")

    # ---- 5c. 多条同名实体 → 不猜，ambiguous_entity ----
    state = StateStore()
    scene = _seed_place(state, "书房")
    _item(state, "抽屉", scene)
    _item(state, "抽屉", scene)
    idx = _put_mention(state, name="抽屉", kind="item", scene=scene,
                       quote="写字台下有个抽屉。")
    res = mention_backfill.materialize_mention(state, idx)
    check("同名实体多条 → ambiguous_entity（不建、不改 mention）",
          res.get("ok") is False and res.get("reason") == "ambiguous_entity"
          and len(state.list_entities(only_world=False)) == 3
          and _log_at(state, idx).get("status") == "open",
          f"res={res!r} row={_log_at(state, idx)!r}")

    # ---- 6. 无场景 / 场景未注册 / 场景不是 place / 无 quote：拒绝且零写入 ----
    state = StateStore()
    scene = _seed_place(state, "书房")
    idx_no_scene = _put_mention(state, name="抽屉", kind="item", scene="",
                                quote="写字台下有个抽屉。")
    before = state.snapshot()
    res_ns = mention_backfill.materialize_mention(state, idx_no_scene)
    check("无场景：拒绝 no_scene，不建实体、不改状态",
          res_ns.get("ok") is False and res_ns.get("entity_id") == ""
          and res_ns.get("reason") == "no_scene"
          and before == state.snapshot()
          and _log_at(state, idx_no_scene).get("status") == "open",
          f"res={res_ns!r} snapshot_equal={before == state.snapshot()}")

    idx_stale = _put_mention(state, name="地窖", kind="place",
                             scene="place_999", quote="码头底下有间地窖。")
    before = state.snapshot()
    res_stale = mention_backfill.materialize_mention(state, idx_stale)
    check("场景未注册：拒绝 scene_not_found（不凭空造场景）",
          res_stale.get("ok") is False
          and res_stale.get("reason") == "scene_not_found"
          and before == state.snapshot(),
          f"res={res_stale!r}")

    not_place = _item(state, "木箱", scene)
    idx_np = _put_mention(state, name="夹层", kind="item", scene=not_place,
                          quote="木箱有个夹层。")
    before = state.snapshot()
    res_np = mention_backfill.materialize_mention(state, idx_np)
    check("场景不是 place：拒绝 scene_not_place",
          res_np.get("ok") is False
          and res_np.get("reason") == "scene_not_place"
          and before == state.snapshot(),
          f"res={res_np!r}")

    state2 = StateStore()
    scene2 = _seed_place(state2, "书房")
    idx_no_quote = _put_mention(state2, name="抽屉", kind="item", scene=scene2,
                                quote="")
    before = state2.snapshot()
    res_nq = mention_backfill.materialize_mention(state2, idx_no_quote)
    check("无 quote：拒绝 no_quote，不建实体、不改状态",
          res_nq.get("ok") is False and res_nq.get("entity_id") == ""
          and res_nq.get("reason") == "no_quote"
          and before == state2.snapshot()
          and _log_at(state2, idx_no_quote).get("status") == "open",
          f"res={res_nq!r} snapshot_equal={before == state2.snapshot()}")

    # ---- 7. 定位：缺失 / 多条歧义；round_no 显式覆盖 ----
    state = StateStore()
    scene = _seed_place(state, "书房")
    idx_round = _put_mention(state, name="抽屉", kind="item", scene=scene,
                             quote="写字台下有个抽屉。", round_no=3)
    check("mention 缺失 → mention_not_found（不抛、不改状态）",
          mention_backfill.materialize_mention(state, 99)
          .get("reason") == "mention_not_found"
          and mention_backfill.materialize_mention(state, "不存在")
          .get("reason") == "mention_not_found",
          "missing")
    res_round = mention_backfill.materialize_mention(
        state, idx_round, round_no=88)
    identity = _entries(state, res_round.get("entity_id", ""), "identity")
    check("round_no 显式给出 → identity.round 用显式轮次",
          res_round.get("ok") is True and len(identity) == 1
          and identity[0].get("round") == 88,
          f"res={res_round!r} identity={identity!r}")

    state = StateStore()
    p1 = _seed_place(state, "书房")
    p2 = _seed_place(state, "码头")
    _put_mention(state, name="抽屉", kind="item", scene=p1,
                 quote="书房里有个抽屉。")
    _put_mention(state, name="抽屉", kind="item", scene=p2,
                 quote="码头有个抽屉。")
    res_amb = mention_backfill.materialize_mention(state, "抽屉")
    check("同一 normalized 多条 mention → ambiguous_mention（不猜）",
          res_amb.get("ok") is False
          and res_amb.get("reason") == "ambiguous_mention"
          and len(state.list_entities(only_world=False)) == 2,
          f"res={res_amb!r}")

    # ---- 8. 不 import main / KP ----
    check("不 import main（运行期 sys.modules）",
          "main" not in sys.modules,
          f"main_loaded={'main' in sys.modules}")
    test_imports = _imported_top_modules(Path(__file__).resolve())
    mod_imports = _imported_top_modules(
        Path(mention_backfill.__file__).resolve())
    check("不 import main / KP（源码 AST：test 无 main；模块仅 coc）",
          "main" not in test_imports and "kp" not in test_imports
          and "main" not in mod_imports and "kp" not in mod_imports
          and mod_imports <= {"__future__", "coc"},
          f"test={sorted(test_imports)} mod={sorted(mod_imports)}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
