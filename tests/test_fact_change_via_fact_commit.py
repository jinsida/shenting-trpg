# -*- coding: utf-8 -*-
"""fact_change.apply_change 转 fact_commit 测试


覆盖：
  1. FACT_COMMIT_ENABLED=1：apply_change 把 change 提案交 fact_commit.commit，
     提案字段与 change 语义一致，条目/台账/返回面不变；
  2. 防递归：fact_commit._commit_change 调 apply_change 带内部标记
     `_via_fact_commit=True`，不再次进入 commit；
  3. FACT_COMMIT_ENABLED=0：保留 direct 旧路径（零 commit 调用）；
  4. 拒绝语义不变：走 commit 与直写的 reason/error/candidates 一致，
     拒绝时条目与台账一字不写。

运行：``python -X utf8 -B tests/test_fact_change_via_fact_commit.py``
只用 StateStore 造状态直调函数；不装配引擎、不联网、不写存档/日志。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from coc import entity_model  # noqa: E402
from coc import fact_change  # noqa: E402
from coc import fact_commit  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

TEXT = "老周如今在码头搬货，手脚麻利。"
OLD = "码头看守"
NEW = "码头搬货"
QUOTE = "老周如今在码头搬货，手脚麻利。"
CAUSE = "码头换了东家，他也换了活计"
TIME = "第3天 上午"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))


def make_state() -> tuple[StateStore, str, str]:
    """状态：第 3 天，已登记 NPC「老周」+ 一条 active identity 旧条目。"""
    state = StateStore()
    state.set_round(3)
    eid = state.create_entity("npc", {"core": {"name": "老周"}}, source="test")
    entry = entity_model.add_entry(
        state, eid, "identity", OLD, quote="老周是码头的看守。",
        source="test", round=1)
    return state, eid, str(entry.get("entry_id") or "")


def change_args(**overrides) -> dict:
    args = {
        "subject": "老周",
        "predicate": "identity",
        "old_value": OLD,
        "new_value": NEW,
        "evidence_quote": QUOTE,
        "cause": CAUSE,
        "time": TIME,
    }
    args.update(overrides)
    return args


def entries_by_id(state: StateStore, eid: str) -> dict:
    return {str(e.get("entry_id") or ""): e
            for e in entity_model.list_entries(state, eid)}


def ledger_rows(state: StateStore) -> list[dict]:
    return fact_change.list_changes(state)


# ============================================================
# 1. 开态：apply_change 走 fact_commit.commit，字段/台账/条目语义一致
# ============================================================
def test_enabled_via_commit() -> None:
    print("\n[1] apply_change 走 fact_commit（FACT_COMMIT_ENABLED=1）")
    old_flag = config.FACT_COMMIT_ENABLED
    old_commit = fact_commit.commit
    calls: list[tuple[tuple, dict, dict]] = []

    def spy(*args, **kwargs):
        res = old_commit(*args, **kwargs)
        calls.append((args, kwargs, res))
        return res

    config.FACT_COMMIT_ENABLED = True
    fact_commit.commit = spy
    try:
        state, eid, old_id = make_state()
        res = fact_change.apply_change(
            state, **change_args(), round_text=TEXT, round_no=3)

        check("开态：调用 fact_commit.commit 一次", len(calls) == 1,
              f"calls={len(calls)}")
        proposal: dict = {}
        if calls:
            _args, kwargs, _rep = calls[0]
            rows = kwargs.get("change_proposals") or []
            proposal = dict(rows[0]) if rows else {}
            check("commit 入参：change_proposals 一条 + round_no + draft",
                  len(rows) == 1
                  and kwargs.get("round_no") == 3
                  and kwargs.get("draft") == TEXT,
                  f"kwargs={kwargs!r}")
        else:
            check("commit 入参：change_proposals 一条 + round_no + draft",
                  False, "no call")
        check("提案字段与 change 语义一致",
              proposal.get("type") == "change"
              and proposal.get("subject") == "老周"
              and proposal.get("predicate") == "identity"
              and proposal.get("old_value") == OLD
              and proposal.get("new_value") == NEW
              and proposal.get("evidence_quote") == QUOTE
              and proposal.get("cause") == CAUSE
              and proposal.get("time") == TIME,
              f"proposal={proposal!r}")

        check("结果 ok/applied 且带回台账行",
              res.get("ok") is True and res.get("applied") is True
              and isinstance(res.get("change"), dict),
              f"res={res!r}")
        rows = ledger_rows(state)
        check("台账写入一行且与返回/提案语义一致",
              len(rows) == 1
              and res.get("change") == rows[-1]
              and rows[0].get("old_value") == OLD
              and rows[0].get("new_value") == NEW
              and rows[0].get("subject_id") == eid
              and rows[0].get("kind") == "identity"
              and rows[0].get("evidence_quote") == QUOTE
              and rows[0].get("cause") == CAUSE
              and rows[0].get("round") == 3,
              f"rows={rows!r}")
        check("结果带回新旧条目副本",
              (res.get("old_entry") or {}).get("entry_id") == old_id
              and (res.get("new_entry") or {}).get("entry_id")
              == (rows[0].get("new_entry_id") if rows else ""),
              f"old={res.get('old_entry')!r} new={res.get('new_entry')!r}")
        by_id = entries_by_id(state, eid)
        old_entry = by_id.get(old_id) or {}
        new_entry = by_id.get((rows[0].get("new_entry_id") if rows else "")) or {}
        check("旧条目失效保留、新条目 active",
              str(old_entry.get("valid_to") or "") == "3"
              and old_entry.get("superseded_by")
              == (rows[0].get("new_entry_id") if rows else None)
              and old_entry.get("content") == OLD
              and new_entry.get("content") == NEW
              and new_entry.get("kind") == "identity"
              and int(new_entry.get("valid_to") or 0) <= 0,
              f"old={old_entry!r} new={new_entry!r}")
    finally:
        fact_commit.commit = old_commit
        config.FACT_COMMIT_ENABLED = old_flag


# ============================================================
# 2. 防递归：commit 内部回写带内部标记，不再二次进 commit
# ============================================================
def test_no_recursion() -> None:
    print("\n[2] 防递归（_commit_change → apply_change 带内部标记）")
    old_flag = config.FACT_COMMIT_ENABLED
    old_apply = fact_change.apply_change
    old_commit = fact_commit.commit
    applies: list[dict] = []
    commits: list[int] = []

    def apply_spy(*args, **kwargs):
        applies.append(dict(kwargs))
        return old_apply(*args, **kwargs)

    def commit_spy(*args, **kwargs):
        commits.append(1)
        return old_commit(*args, **kwargs)

    config.FACT_COMMIT_ENABLED = True
    fact_change.apply_change = apply_spy
    fact_commit.commit = commit_spy
    try:
        state, eid, old_id = make_state()
        proposal = change_args()
        proposal["type"] = "change"
        rep = fact_commit.commit(
            state, change_proposals=[proposal], round_no=3, draft=TEXT)

        check("commit 成功 1 条、0 拒绝",
              len(rep.get("applied") or []) == 1
              and len(rep.get("rejected") or []) == 0,
              f"rep={rep!r}")
        check("commit 只被调用一次（未递归）", len(commits) == 1,
              f"commits={len(commits)}")
        check("回写 apply_change 只调一次且带 _via_fact_commit=True",
              len(applies) == 1
              and applies[0].get("_via_fact_commit") is True,
              f"applies={applies!r}")
        check("状态仍只写一次（台账 1 行、旧条目失效）",
              len(ledger_rows(state)) == 1
              and str((entries_by_id(state, eid).get(old_id) or {})
                      .get("valid_to") or "") == "3",
              f"rows={ledger_rows(state)!r}")
    finally:
        fact_commit.commit = old_commit
        fact_change.apply_change = old_apply
        config.FACT_COMMIT_ENABLED = old_flag


# ============================================================
# 3. 关态：apply_change 仍直写（零 commit 调用）
# ============================================================
def test_disabled_direct() -> None:
    print("\n[3] 开关 0 直写（FACT_COMMIT_ENABLED=0）")
    old_flag = config.FACT_COMMIT_ENABLED
    old_commit = fact_commit.commit
    calls: list[int] = []

    def commit_spy(*args, **kwargs):
        calls.append(1)
        return old_commit(*args, **kwargs)

    config.FACT_COMMIT_ENABLED = False
    fact_commit.commit = commit_spy
    try:
        state, eid, old_id = make_state()
        res = fact_change.apply_change(
            state, **change_args(), round_text=TEXT, round_no=3)

        check("关态：零 fact_commit.commit 调用", len(calls) == 0,
              f"calls={len(calls)}")
        rows = ledger_rows(state)
        check("关态：直写仍成功、台账 1 行、旧条目失效",
              res.get("ok") is True and res.get("applied") is True
              and len(rows) == 1
              and str((entries_by_id(state, eid).get(old_id) or {})
                      .get("valid_to") or "") == "3",
              f"res={res!r} rows={rows!r}")
        check("关态：结果形状与开态一致",
              isinstance(res.get("change"), dict)
              and (res.get("old_entry") or {}).get("entry_id") == old_id
              and (res.get("new_entry") or {}).get("content") == NEW,
              f"res={res!r}")
    finally:
        fact_commit.commit = old_commit
        config.FACT_COMMIT_ENABLED = old_flag


# ============================================================
# 4. 拒绝语义：走 commit 与直写的 reason/error/candidates 一致，零写入
# ============================================================
def test_rejection_semantics() -> None:
    print("\n[4] 拒绝语义不变（开态走 commit vs 关态直写）")
    old_flag = config.FACT_COMMIT_ENABLED
    try:
        state, eid, old_id = make_state()
        bad = change_args(old_value="码头的看门人")

        config.FACT_COMMIT_ENABLED = True
        via = fact_change.apply_change(
            state, **bad, round_text=TEXT, round_no=3)
        config.FACT_COMMIT_ENABLED = False
        direct = fact_change.apply_change(
            state, **bad, round_text=TEXT, round_no=3)

        check("拒绝：ok=False / applied=False / 固定 reason",
              via.get("ok") is False and via.get("applied") is False
              and via.get("reason") == "old_not_matched"
              and bool(via.get("error")),
              f"via={via!r}")
        check("拒绝：reason/error/candidates 与直写逐项一致",
              via.get("reason") == direct.get("reason")
              and via.get("error") == direct.get("error")
              and via.get("candidates") == direct.get("candidates")
              and bool(via.get("candidates")),
              f"via={via!r} direct={direct!r}")
        check("拒绝：条目与台账一字不写",
              len(entries_by_id(state, eid)) == 1
              and len(ledger_rows(state)) == 0
              and str((entries_by_id(state, eid).get(old_id) or {})
                      .get("valid_to") or "0") in ("0", "None", ""),
              f"entries={entries_by_id(state, eid)!r} "
              f"rows={ledger_rows(state)!r}")
    finally:
        config.FACT_COMMIT_ENABLED = old_flag


def main() -> int:
    print("=" * 60)
    print("fact_change 转 fact_commit · "
          "tests/test_fact_change_via_fact_commit.py")
    print("=" * 60)
    test_enabled_via_commit()
    test_no_recursion()
    test_disabled_direct()
    test_rejection_semantics()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("\n" + "-" * 60)
    print(f"结果：{passed}/{total} 通过")
    failed = [name for name, ok, _ in RESULTS if not ok]
    if failed:
        print("FAILED: " + ", ".join(failed))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
