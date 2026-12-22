# -*- coding: utf-8 -*-
"""item_identity：item 的 detail entries 作为称呼候选。

  1. 读 item 的 detail 条目作为物品称呼；resolve_item_mention("断口") 归到父 item；
  2. 旧 name/alias 解析与 matched_by 顺序不退化；
  3. 多候选不猜（同名 detail / 同名 alias → ambiguous，entity_id=""）；
  4. 只读：不新建实体、不写 state。

运行：``python -X utf8 -B tests/test_item_identity_detail_entries.py``
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import entity_model  # noqa: E402
from coc import item_identity  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _item(state, name, aliases=()):
    """建一个 item 实体并返回 id（core.aliases 可空）。"""
    core = {"name": name}
    if aliases:
        core["aliases"] = list(aliases)
    return state.create_entity("item", {"core": core},
                               source="seed", round_no=0)


def _add_detail(state, entity_id, text, round_no=1):
    return entity_model.add_entry(
        state, entity_id, "detail", text,
        quote=text, source="entity_scan", round=round_no)


def _entity_count(state) -> int:
    return len(state.list_entities(only_world=False))


def _snapshot(state) -> str:
    """状态库只读快照，用于证明 resolve 不写 state。"""
    try:
        return repr(state.snapshot())
    except Exception:      # noqa: BLE001 - 快照不可用则不用于该断言
        return ""


def main() -> int:
    print("item_identity detail entries 称呼候选：")

    # ---- 1. detail 称呼 → 父 item（断口→整件）----
    state = StateStore()
    bone_id = _item(state, "骨头")
    _add_detail(state, bone_id, "断口", round_no=3)
    before = _snapshot(state)
    count_before = _entity_count(state)
    res = item_identity.resolve_item_mention(state, "断口")
    check("detail 称呼「断口」→ 父 item「骨头」",
          isinstance(res, dict)
          and res.get("entity_id") == bone_id
          and res.get("canonical_name") == "骨头"
          and res.get("ambiguous") is False,
          f"res={res!r} bone={bone_id!r}")
    check("resolve 只读：不建实体、不写 state",
          _entity_count(state) == count_before
          and (not before or _snapshot(state) == before),
          f"count_before={count_before} "
          f"entities={state.list_entities(only_world=False)!r}")

    # ---- 2. 旧 name / alias 不变 ----
    state = StateStore()
    key_id = _item(state, "铜钥匙", aliases=("旧钥匙",))
    entity_model.add_entry(state, key_id, "alias", "黄铜钥匙",
                           quote="黄铜钥匙", source="entity_scan", round=1)
    res_name = item_identity.resolve_item_mention(state, "铜钥匙")
    res_core_alias = item_identity.resolve_item_mention(state, "旧钥匙")
    res_entry_alias = item_identity.resolve_item_mention(state, "黄铜钥匙")
    check("旧精确 name 解析不变（matched_by=exact）",
          isinstance(res_name, dict)
          and res_name.get("entity_id") == key_id
          and res_name.get("matched_by") == "exact"
          and res_name.get("ambiguous") is False,
          f"res={res_name!r}")
    check("旧 core.aliases / alias 条目解析不变（matched_by=alias）",
          isinstance(res_core_alias, dict)
          and res_core_alias.get("entity_id") == key_id
          and res_core_alias.get("matched_by") == "alias"
          and isinstance(res_entry_alias, dict)
          and res_entry_alias.get("entity_id") == key_id
          and res_entry_alias.get("matched_by") == "alias",
          f"core={res_core_alias!r} entry={res_entry_alias!r}")

    # ---- 3. name 优先级高于 detail（顺序不退化）----
    state = StateStore()
    key_id = _item(state, "铜钥匙")
    box_id = _item(state, "木盒")
    _add_detail(state, box_id, "铜钥匙", round_no=2)
    res = item_identity.resolve_item_mention(state, "铜钥匙")
    check("精确 name 优先于别件 detail 候选",
          isinstance(res, dict)
          and res.get("entity_id") == key_id
          and res.get("matched_by") == "exact"
          and res.get("ambiguous") is False,
          f"res={res!r} key={key_id!r} box={box_id!r}")

    # ---- 4. 多候选不猜：同名 detail 两件 → ambiguous ----
    state = StateStore()
    a_id = _item(state, "骨头甲")
    b_id = _item(state, "骨头乙")
    _add_detail(state, a_id, "断口", round_no=4)
    _add_detail(state, b_id, "断口", round_no=4)
    res = item_identity.resolve_item_mention(state, "断口")
    cand_ids = {c.get("entity_id") for c in (res or {}).get("candidates") or []}
    check("同名 detail 多候选 → ambiguous，不猜",
          isinstance(res, dict)
          and res.get("ambiguous") is True
          and res.get("entity_id") == ""
          and cand_ids == {a_id, b_id},
          f"res={res!r} a={a_id!r} b={b_id!r}")

    # ---- 5. 多候选不猜：旧同名 alias 语义不退化 ----
    state = StateStore()
    a_id = _item(state, "零件甲")
    b_id = _item(state, "零件乙")
    entity_model.add_entry(state, a_id, "alias", "通用零件",
                           quote="通用零件", source="entity_scan", round=1)
    entity_model.add_entry(state, b_id, "alias", "通用零件",
                           quote="通用零件", source="entity_scan", round=1)
    res = item_identity.resolve_item_mention(state, "通用零件")
    cand_ids = {c.get("entity_id") for c in (res or {}).get("candidates") or []}
    check("旧同名 alias 多候选 → ambiguous，不猜",
          isinstance(res, dict)
          and res.get("ambiguous") is True
          and res.get("entity_id") == ""
          and res.get("matched_by") == "alias"
          and cand_ids == {a_id, b_id},
          f"res={res!r}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
