# -*- coding: utf-8 -*-
"""mention_backfill identity 写入转 fact_commit 测试


覆盖：
  1. FACT_COMMIT_ENABLED=1：materialize_mention 新建实体的 identity 走
     fact_commit.commit，提案带 entity_id / kind=identity / content=name /
     quote=mention.quote / draft=quote；
  2. entity_id 不串：提案指向新建实体；同名两实体时拒绝（不猜、不 commit）；
  3. 幂等：重复调用不重复追加 identity，也不重复进 commit；
  4. 开关 0：保留 direct add_entry 旧路径（零 commit 调用）；
  5. quote 校验不成立（提交器拒绝）：不写 identity、不回落直写、mention
     不标 resolved；
  6. alias 不在本次收口：materialize_mention 只写 identity，不写 alias。

运行：``python -X utf8 -B tests/test_mention_backfill_identity_via_fact_commit.py``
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
from coc import entity_scan  # noqa: E402
from coc import fact_commit  # noqa: E402
from coc import mention_backfill  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


def make_state() -> StateStore:
    state = StateStore()
    state.register_type("clock", 1, "测试用 clock")
    state.register_type(entity_scan.MENTION_LOG_TYPE, 1,
                        entity_scan.MENTION_LOG_TYPE_DESC)
    return state


def add_place(state: StateStore, name: str = "房间") -> str:
    return state.create_entity("place", {"core": {"name": name}},
                               source="test")


def add_npc(state: StateStore, name: str) -> str:
    return state.create_entity("npc", {"core": {"name": name}}, source="test")


def identity_entries(state: StateStore, entity_id: str) -> list[dict]:
    return [e for e in entity_model.list_entries(state, entity_id)
            if e.get("kind") == "identity"]


def put_mention(state: StateStore, *, scene: str, name: str = "王五",
                quote: str = "王五推开门。", kind: str = "npc",
                round_no: int = 7) -> None:
    row = {
        "mention_id": "m1",
        "kind": kind,
        "name": name,
        "normalized": entity_scan.name_key(name),
        "scene": scene,
        "quote": quote,
        "round": round_no,
        "status": "open",
    }
    state.set_data(entity_scan.MENTION_LOG_TYPE, entity_scan.MENTION_LOG_KEY,
                   [row])


def mention_rows(state: StateStore) -> list[dict]:
    return state.get_data(entity_scan.MENTION_LOG_TYPE,
                          entity_scan.MENTION_LOG_KEY, []) or []


def _spy():
    old = fact_commit.commit
    calls: list[tuple[tuple, dict, dict]] = []

    def spy(*args, **kwargs):
        res = old(*args, **kwargs)
        calls.append((args, kwargs, res))
        return res

    return old, calls, spy


# ============================================================
# 1. 开态：identity 走 fact_commit
# ============================================================
def test_identity_via_commit_enabled() -> None:
    print("\n[1] identity 写入（FACT_COMMIT_ENABLED=1）")
    old_flag = config.FACT_COMMIT_ENABLED
    old, calls, spy = _spy()
    fact_commit.commit = spy
    try:
        config.FACT_COMMIT_ENABLED = True
        state = make_state()
        scene = add_place(state)
        put_mention(state, scene=scene, quote="王五推开门。")

        res = mention_backfill.materialize_mention(state, "m1")
        eid = str(res.get("entity_id") or "")
        check("开态：created 且调用 fact_commit.commit 一次",
              res.get("ok") and res.get("reason") == "created"
              and len(calls) == 1,
              f"res={res!r} calls={len(calls)}")

        proposal: dict = {}
        draft = ""
        round_arg = None
        if calls:
            _args, kwargs, _res = calls[0]
            rows = kwargs.get("assert_proposals") or []
            proposal = rows[0] if rows else {}
            draft = kwargs.get("draft", "")
            round_arg = kwargs.get("round_no")
        check("提案：entity_id 指向新建实体 + kind=identity",
              bool(eid) and proposal.get("entity_id") == eid
              and proposal.get("kind") == "identity",
              f"eid={eid!r} proposal={proposal!r}")
        check("提案：content=name / quote=mention.quote / draft=quote",
              proposal.get("content") == "王五"
              and proposal.get("entity") == "王五"
              and proposal.get("quote") == "王五推开门。"
              and draft == "王五推开门。"
              and round_arg == 7,
              f"proposal={proposal!r} draft={draft!r} round={round_arg!r}")
        check("提交成功：identity 一条且经 fact_commit 写面",
              calls and calls[0][2].get("counts", {}).get("applied_assert") == 1,
              f"report={calls[0][2].get('counts') if calls else None} "
              f"rejected={calls[0][2].get('rejected') if calls else None}")
        rows = identity_entries(state, eid)
        entry = rows[0] if rows else {}
        check("条目：source=fact_commit / source_type=assertion / quote=mention",
              len(rows) == 1
              and entry.get("source") == "fact_commit"
              and entry.get("source_type") == "assertion"
              and entry.get("content") == "王五"
              and entry.get("quote") == "王五推开门。",
              f"row={entry!r}")
        m = mention_rows(state)[0]
        check("mention：status=resolved / entity_id 指向新实体",
              m.get("status") == "resolved" and m.get("entity_id") == eid,
              f"mention={m!r}")

        # 幂等：重复 materialize 不再进 commit、不追加 identity
        res2 = mention_backfill.materialize_mention(state, "m1")
        check("开态幂等：重复调用 already_resolved、不再 commit、仍一条",
              res2.get("ok") and res2.get("reason") == "already_resolved"
              and len(calls) == 1 and len(identity_entries(state, eid)) == 1,
              f"res2={res2!r} calls={len(calls)} "
              f"entries={len(identity_entries(state, eid))}")
    finally:
        fact_commit.commit = old
        config.FACT_COMMIT_ENABLED = old_flag


# ============================================================
# 2. 同名实体：不猜、不串写
# ============================================================
def test_entity_id_not_crossed() -> None:
    print("\n[2] 同名实体 entity_id 不串")
    old_flag = config.FACT_COMMIT_ENABLED
    old, calls, spy = _spy()
    fact_commit.commit = spy
    try:
        config.FACT_COMMIT_ENABLED = True
        state = make_state()
        scene = add_place(state)
        first = add_npc(state, "张三")
        second = add_npc(state, "张三")
        put_mention(state, scene=scene, name="张三", quote="张三走进来。")

        res = mention_backfill.materialize_mention(state, "m1")
        check("同名两实体：ambiguous_entity 拒绝且零 commit",
              not res.get("ok") and res.get("reason") == "ambiguous_entity"
              and len(calls) == 0,
              f"res={res!r} calls={len(calls)}")
        check("同名两实体：两实体都无 identity 条目",
              identity_entries(state, first) == []
              and identity_entries(state, second) == [],
              f"first={identity_entries(state, first)!r} "
              f"second={identity_entries(state, second)!r}")
    finally:
        fact_commit.commit = old
        config.FACT_COMMIT_ENABLED = old_flag


# ============================================================
# 3. 开关 0：保留 direct 路径
# ============================================================
def test_direct_when_disabled() -> None:
    print("\n[3] identity 写入（FACT_COMMIT_ENABLED=0）")
    old_flag = config.FACT_COMMIT_ENABLED
    old, calls, spy = _spy()
    fact_commit.commit = spy
    try:
        config.FACT_COMMIT_ENABLED = False
        state = make_state()
        scene = add_place(state)
        put_mention(state, scene=scene, name="李四",
                    quote="李四站在门口。")

        res = mention_backfill.materialize_mention(state, "m1")
        eid = str(res.get("entity_id") or "")
        check("关态：零 fact_commit 调用", len(calls) == 0,
              f"calls={len(calls)}")
        rows = identity_entries(state, eid)
        entry = rows[0] if rows else {}
        check("关态：保留 direct add_entry（source=backfill / quote=mention）",
              res.get("ok") and res.get("reason") == "created"
              and len(rows) == 1
              and entry.get("source") == "backfill"
              and entry.get("content") == "李四"
              and entry.get("quote") == "李四站在门口。",
              f"res={res!r} row={entry!r}")
        res2 = mention_backfill.materialize_mention(state, "m1")
        check("关态幂等：重复调用仍只有一条 identity",
              res2.get("reason") == "already_resolved"
              and len(identity_entries(state, eid)) == 1,
              f"res2={res2!r} entries={len(identity_entries(state, eid))}")
    finally:
        fact_commit.commit = old
        config.FACT_COMMIT_ENABLED = old_flag


# ============================================================
# 4. quote 校验不成立：拒绝、不回落
# ============================================================
def test_quote_rejected_no_fallback() -> None:
    print("\n[4] quote 校验不成立（拒绝不回落直写）")
    old_flag = config.FACT_COMMIT_ENABLED
    old, calls, spy = _spy()
    fact_commit.commit = spy
    try:
        config.FACT_COMMIT_ENABLED = True
        state = make_state()
        scene = add_place(state)
        # quote 含非断言字面（猜测标记），提交器按 check_fact 拒绝
        put_mention(state, scene=scene, name="赵六", quote="赵六似乎来过。")

        res = mention_backfill.materialize_mention(state, "m1")
        eid = str(res.get("entity_id") or "")
        res_report = calls[0][2] if calls else {}
        rejected = res_report.get("rejected") or []
        check("提交器拒绝：零 identity、不回落 direct、返回 identity_failed",
              not res.get("ok")
              and str(res.get("reason") or "").startswith("identity_failed:")
              and "guess_marker" in str(res.get("reason") or "")
              and len(calls) == 1
              and res_report.get("counts", {}).get("applied_assert") == 0
              and rejected
              and rejected[0].get("reason") == "guess_marker"
              and (not eid or identity_entries(state, eid) == []),
              f"res={res!r} rejected={rejected!r} "
              f"entries={identity_entries(state, eid) if eid else []!r}")
        m = mention_rows(state)[0]
        check("拒绝后 mention 未标 resolved（不假装已落库）",
              m.get("status") == "open",
              f"mention={m!r}")
    finally:
        fact_commit.commit = old
        config.FACT_COMMIT_ENABLED = old_flag


# ============================================================
# 5. alias 不转：materialize 不写 alias（零 alias 条目）
# ============================================================
def test_no_alias_written() -> None:
    print("\n[5] alias 不在本次收口")
    old_flag = config.FACT_COMMIT_ENABLED
    old, calls, spy = _spy()
    fact_commit.commit = spy
    try:
        config.FACT_COMMIT_ENABLED = True
        state = make_state()
        scene = add_place(state)
        put_mention(state, scene=scene, name="周叔", quote="周叔笑了笑。")

        res = mention_backfill.materialize_mention(state, "m1")
        eid = str(res.get("entity_id") or "")
        all_rows = entity_model.list_entries(state, eid) if eid else []
        aliases = [e for e in all_rows if e.get("kind") == "alias"]
        check("只写 identity、零 alias 条目",
              res.get("ok") and aliases == []
              and len(identity_entries(state, eid)) == 1,
              f"res={res!r} aliases={aliases!r}")
    finally:
        fact_commit.commit = old
        config.FACT_COMMIT_ENABLED = old_flag


def main() -> int:
    print("=" * 60)
    print("mention_backfill identity 转 fact_commit · "
          "tests/test_mention_backfill_identity_via_fact_commit.py")
    print("=" * 60)
    test_identity_via_commit_enabled()
    test_entity_id_not_crossed()
    test_direct_when_disabled()
    test_quote_rejected_no_fallback()
    test_no_alias_written()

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
