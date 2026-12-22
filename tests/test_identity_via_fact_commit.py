# -*- coding: utf-8 -*-
"""identity 写入转 fact_commit 测试


覆盖：
  1. fact_commit._commit_assert 支持提案带 entity_id：存在校验通过则直接使用
     （同名实体时不走 resolve_mention 的兄弟/子串解析），缺省/无效则回落
     resolve_mention；
  2. structured_extraction._write_identity_entry 在 FACT_COMMIT_ENABLED=1 时
     走 fact_commit.commit：identity 提案带 entity_id，quote=name、draft=name；
  3. 未开启时保留原 direct add_entry 路径（零 commit 调用）；
  4. 幂等：重复调用不重复追加 identity 条目。

运行：``python -X utf8 -B tests/test_identity_via_fact_commit.py``
只用 StateStore 造状态直调函数；不装配引擎、不联网、不写存档/日志。
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from coc import entity_model  # noqa: E402
from coc import fact_commit  # noqa: E402
from coc import structured_extraction  # noqa: E402
from engine.state_store import StateStore  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" | {detail}" if detail else ""))


def make_state() -> StateStore:
    state = StateStore()
    state.register_type("clock", 1, "测试用 clock")
    return state


def add_npc(state: StateStore, name: str) -> str:
    return state.create_entity("npc", {"core": {"name": name}}, source="test")


def identity_entries(state: StateStore, entity_id: str) -> list[dict]:
    return [e for e in entity_model.list_entries(state, entity_id)
            if e.get("kind") == "identity"]


# ============================================================
# 1. fact_commit._commit_assert：entity_id 直接使用 + 存在校验 + 回落
# ============================================================
def test_entity_id_direct_and_fallback() -> None:
    print("\n[1] fact_commit 提案 entity_id")
    state = make_state()
    first = add_npc(state, "张三")
    second = add_npc(state, "张三")

    # 无 entity_id：原 resolve_mention 行为（同名取先登记）
    base = fact_commit.commit(
        state,
        assert_proposals=[{
            "type": "assert", "entity": "张三", "kind": "identity",
            "content": "张三", "quote": "张三",
        }],
        round_no=0, draft="张三")
    got = (base.get("applied") or [{}])[0].get("entity_id")
    check("无 entity_id：仍走 resolve_mention（落先登记的同名实体）",
          base.get("counts", {}).get("applied_assert") == 1 and got == first,
          f"applied={base.get('applied')}")

    # 带 entity_id：存在校验通过则直接用，避免同名解析到 first
    with_eid = fact_commit.commit(
        state,
        assert_proposals=[{
            "type": "assert", "entity": "张三", "entity_id": second,
            "kind": "identity", "content": "张三", "quote": "张三",
        }],
        round_no=0, draft="张三")
    got2 = (with_eid.get("applied") or [{}])[0].get("entity_id")
    check("带 entity_id：直接用提案 id（落 second 而非同名 first）",
          with_eid.get("counts", {}).get("applied_assert") == 1
          and got2 == second,
          f"applied={with_eid.get('applied')}")
    check("带 entity_id：first/second 各一条 identity，不串写",
          len(identity_entries(state, first)) == 1
          and len(identity_entries(state, second)) == 1)

    # entity_id 不存在（存在校验失败）→ 回落 resolve_mention
    third = add_npc(state, "李四")
    fallback = fact_commit.commit(
        state,
        assert_proposals=[{
            "type": "assert", "entity": "李四", "entity_id": "npc_999",
            "kind": "identity", "content": "李四", "quote": "李四",
        }],
        round_no=0, draft="李四")
    got3 = (fallback.get("applied") or [{}])[0].get("entity_id")
    check("entity_id 不存在：回落 resolve_mention 写入已登记实体",
          fallback.get("counts", {}).get("applied_assert") == 1
          and got3 == third and len(identity_entries(state, third)) == 1,
          f"applied={fallback.get('applied')}")

    # entity_id 不存在且名字也解析不到 → 仍按原 unresolved_entity 拒绝、零写入
    before = state.snapshot()
    unresolved = fact_commit.commit(
        state,
        assert_proposals=[{
            "type": "assert", "entity": "无名", "entity_id": "npc_999",
            "kind": "identity", "content": "无名", "quote": "无名",
        }],
        round_no=0, draft="无名")
    rejected = unresolved.get("rejected") or []
    check("entity_id 与名字都不可解析：rejected unresolved_entity、零写入",
          unresolved.get("counts", {}).get("applied_assert") == 0
          and rejected and rejected[0].get("reason") == "unresolved_entity"
          and state.snapshot() == before,
          f"rejected={rejected}")


# ============================================================
# 2. structured_extraction：开态走 fact_commit（提案带 entity_id）
# ============================================================
def test_identity_via_commit_enabled() -> None:
    print("\n[2] _write_identity_entry（FACT_COMMIT_ENABLED=1）")
    old_flag = config.FACT_COMMIT_ENABLED
    old_commit = fact_commit.commit
    calls: list[tuple[tuple, dict]] = []

    def spy(*args, **kwargs):
        calls.append((args, kwargs))
        return old_commit(*args, **kwargs)

    config.FACT_COMMIT_ENABLED = True
    fact_commit.commit = spy
    try:
        state = make_state()
        first = add_npc(state, "王五")
        second = add_npc(state, "王五")
        module = structured_extraction.StructuredExtraction()
        ctx = SimpleNamespace(state=state)

        module._write_identity_entry(ctx, second, "王五", "npc", "档案管理员")

        check("开态：调用 fact_commit.commit 一次", len(calls) == 1,
              f"calls={len(calls)}")
        proposal = {}
        draft = ""
        if calls:
            _args, kwargs = calls[0]
            rows = kwargs.get("assert_proposals") or []
            proposal = rows[0] if rows else {}
            draft = kwargs.get("draft", "")
        check("提案：identity + entity_id 指向目标实体",
              proposal.get("kind") == "identity"
              and proposal.get("entity_id") == second,
              f"proposal={proposal}")
        check("提案：quote=name 且 draft=name（程序登记面）",
              proposal.get("quote") == "王五"
              and proposal.get("entity") == "王五"
              and draft == "王五",
              f"proposal={proposal} draft={draft!r}")
        check("提案：content 仍为 name：brief",
              proposal.get("content") == "王五：档案管理员",
              f"content={proposal.get('content')!r}")

        rows_second = identity_entries(state, second)
        check("开态：identity 条目落入 entity_id 指定实体（未串到同名 first）",
              len(rows_second) == 1 and len(identity_entries(state, first)) == 0)
        row = rows_second[0] if rows_second else {}
        check("开态：条目经 fact_commit 写面（source/source_type/quote）",
              row.get("source") == "fact_commit"
              and row.get("source_type") == "assertion"
              and row.get("quote") == "王五"
              and row.get("content") == "王五：档案管理员",
              f"row={row}")

        # 幂等：第二次调用不再进 commit、不追加
        module._write_identity_entry(ctx, second, "王五", "npc", "档案管理员")
        check("开态幂等：重复调用不再 commit、仍只有一条 identity",
              len(calls) == 1 and len(identity_entries(state, second)) == 1,
              f"calls={len(calls)} entries={len(identity_entries(state, second))}")
    finally:
        fact_commit.commit = old_commit
        config.FACT_COMMIT_ENABLED = old_flag


# ============================================================
# 3. 关态保留 direct 路径
# ============================================================
def test_identity_direct_when_disabled() -> None:
    print("\n[3] _write_identity_entry（FACT_COMMIT_ENABLED=0）")
    old_flag = config.FACT_COMMIT_ENABLED
    old_commit = fact_commit.commit
    calls: list[tuple[tuple, dict]] = []

    def spy(*args, **kwargs):
        calls.append((args, kwargs))
        return old_commit(*args, **kwargs)

    config.FACT_COMMIT_ENABLED = False
    fact_commit.commit = spy
    try:
        state = make_state()
        eid = add_npc(state, "赵六")
        module = structured_extraction.StructuredExtraction()
        ctx = SimpleNamespace(state=state)

        module._write_identity_entry(ctx, eid, "赵六", "npc", "")
        module._write_identity_entry(ctx, eid, "赵六", "npc", "")

        check("关态：零 fact_commit 调用", len(calls) == 0,
              f"calls={len(calls)}")
        rows = identity_entries(state, eid)
        row = rows[0] if rows else {}
        check("关态：保留 direct add_entry（source=structured_extraction / quote 空）",
              len(rows) == 1
              and row.get("source") == "structured_extraction"
              and row.get("quote") == ""
              and row.get("content") == "赵六",
              f"row={row}")
        check("关态幂等：重复调用仍只有一条 identity", len(rows) == 1)
    finally:
        fact_commit.commit = old_commit
        config.FACT_COMMIT_ENABLED = old_flag


def main() -> int:
    print("=" * 60)
    print("identity 写入转 fact_commit · tests/test_identity_via_fact_commit.py")
    print("=" * 60)
    test_entity_id_direct_and_fallback()
    test_identity_via_commit_enabled()
    test_identity_direct_when_disabled()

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
