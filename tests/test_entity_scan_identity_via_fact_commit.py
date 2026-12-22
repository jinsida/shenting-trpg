# -*- coding: utf-8 -*-
"""entity_scan identity 写入转 fact_commit 测试


覆盖：
  1. FACT_COMMIT_ENABLED=1：apply_mentions 新建实体的 identity 走
     fact_commit.commit，提案带 entity_id / kind=identity / content=name /
     quote=mention / draft=narrative；
  2. entity_id 不串：同名两实体时只落到指定 entity_id；
  3. 幂等：重复调用不重复追加 identity，也不重复进 commit；
  4. 开关 0：保留 direct add_entry 旧路径（零 commit 调用）；
  5. quote 不成立：mention 不在叙事 / evidence 取不到 → 提交器拒绝、
     不写 identity、不猜、不回落直写；
  6. alias 不在本次收口：alias 写入仍直写（零 commit 调用）。

运行：``python -X utf8 -B tests/test_entity_scan_identity_via_fact_commit.py``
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


def _mention(text, *, kind="person", alias_of="", importance="minor",
             parent_text="", slot="", identity_slot="", slot_evidence=""):
    return {"text": text, "kind": kind, "alias_of": alias_of,
            "importance": importance, "parent_text": parent_text,
            "slot": slot, "identity_slot": identity_slot,
            "slot_evidence": slot_evidence}


def _row(report, text) -> dict:
    for row in report.get("mentions") or []:
        if row.get("text") == text:
            return row
    return {}


# ============================================================
# 1. 开态：apply_mentions 新建实体 → identity 走 fact_commit
# ============================================================
def test_identity_via_commit_enabled() -> None:
    print("\n[1] identity 写入（FACT_COMMIT_ENABLED=1）")
    old_flag = config.FACT_COMMIT_ENABLED
    old_ev = config.ENTITY_EVIDENCE_CHAIN
    old_commit = fact_commit.commit
    calls: list[tuple[tuple, dict, dict]] = []

    def spy(*args, **kwargs):
        res = old_commit(*args, **kwargs)
        calls.append((args, kwargs, res))
        return res

    config.FACT_COMMIT_ENABLED = True
    config.ENTITY_EVIDENCE_CHAIN = False
    fact_commit.commit = spy
    try:
        state = make_state()
        narrative = "王五推开门，屋里很暗。"
        report = entity_scan.apply_mentions(
            state, [_mention("王五")],
            entity_scan.known_entities(state), round_no=3,
            narrative_text=narrative)
        row = _row(report, "王五")
        new_id = str(row.get("matched_id") or "")

        check("开态：调用 fact_commit.commit 一次", len(calls) == 1,
              f"calls={len(calls)}")
        proposal: dict = {}
        draft = ""
        res: dict = {}
        if calls:
            _args, kwargs, res = calls[0]
            rows = kwargs.get("assert_proposals") or []
            proposal = rows[0] if rows else {}
            draft = kwargs.get("draft", "")
        check("提案：entity_id 指向新建实体 + kind=identity",
              bool(new_id)
              and proposal.get("entity_id") == new_id
              and proposal.get("kind") == "identity",
              f"new_id={new_id!r} proposal={proposal!r}")
        check("提案：content=name / quote=mention / draft=narrative",
              proposal.get("content") == "王五"
              and proposal.get("entity") == "王五"
              and proposal.get("quote") == "王五"
              and draft == narrative,
              f"proposal={proposal!r} draft={draft!r}")
        check("提交成功：identity 只有一条且经 fact_commit 写面",
              res.get("counts", {}).get("applied_assert") == 1,
              f"counts={res.get('counts')} rejected={res.get('rejected')}")
        rows = identity_entries(state, new_id)
        entry = rows[0] if rows else {}
        check("条目：source=fact_commit / source_type=assertion / quote=mention",
              len(rows) == 1
              and entry.get("source") == "fact_commit"
              and entry.get("source_type") == "assertion"
              and entry.get("content") == "王五"
              and entry.get("quote") == "王五",
              f"row={entry!r}")

        # 幂等：重复调用不再进 commit、不追加
        entity_scan._write_identity(state, new_id, "王五", 3,
                                    mention="王五", narrative=narrative)
        check("开态幂等：重复写不再 commit、identity 仍一条",
              len(calls) == 1 and len(identity_entries(state, new_id)) == 1,
              f"calls={len(calls)} entries={len(identity_entries(state, new_id))}")
    finally:
        fact_commit.commit = old_commit
        config.FACT_COMMIT_ENABLED = old_flag
        config.ENTITY_EVIDENCE_CHAIN = old_ev


# ============================================================
# 2. entity_id 不串（同名两实体）
# ============================================================
def test_entity_id_not_crossed() -> None:
    print("\n[2] 同名实体 entity_id 不串")
    old_flag = config.FACT_COMMIT_ENABLED
    old_ev = config.ENTITY_EVIDENCE_CHAIN
    old_commit = fact_commit.commit
    calls: list[tuple[tuple, dict, dict]] = []

    def spy(*args, **kwargs):
        res = old_commit(*args, **kwargs)
        calls.append((args, kwargs, res))
        return res

    config.FACT_COMMIT_ENABLED = True
    config.ENTITY_EVIDENCE_CHAIN = False
    fact_commit.commit = spy
    try:
        state = make_state()
        first = add_npc(state, "张三")
        second = add_npc(state, "张三")
        entity_scan._write_identity(state, second, "张三", 2,
                                    mention="张三", narrative="张三走进来。")
        proposal: dict = {}
        if calls:
            _args, kwargs, _res = calls[0]
            rows = kwargs.get("assert_proposals") or []
            proposal = rows[0] if rows else {}
        check("提案 entity_id 为指定实体（非同名 first）",
              proposal.get("entity_id") == second,
              f"proposal={proposal!r} first={first!r} second={second!r}")
        check("条目落入 second，first 无 identity",
              len(identity_entries(state, second)) == 1
              and len(identity_entries(state, first)) == 0,
              f"second={len(identity_entries(state, second))} "
              f"first={len(identity_entries(state, first))}")
    finally:
        fact_commit.commit = old_commit
        config.FACT_COMMIT_ENABLED = old_flag
        config.ENTITY_EVIDENCE_CHAIN = old_ev


# ============================================================
# 3. 开关 0：保留 direct 路径
# ============================================================
def test_identity_direct_when_disabled() -> None:
    print("\n[3] identity 写入（FACT_COMMIT_ENABLED=0）")
    old_flag = config.FACT_COMMIT_ENABLED
    old_ev = config.ENTITY_EVIDENCE_CHAIN
    old_commit = fact_commit.commit
    calls: list[tuple[tuple, dict, dict]] = []

    def spy(*args, **kwargs):
        res = old_commit(*args, **kwargs)
        calls.append((args, kwargs, res))
        return res

    config.FACT_COMMIT_ENABLED = False
    config.ENTITY_EVIDENCE_CHAIN = False
    fact_commit.commit = spy
    try:
        state = make_state()
        narrative = "李四站在门口。"
        report = entity_scan.apply_mentions(
            state, [_mention("李四")],
            entity_scan.known_entities(state), round_no=4,
            narrative_text=narrative)
        eid = str(_row(report, "李四").get("matched_id") or "")
        check("关态：零 fact_commit 调用", len(calls) == 0,
              f"calls={len(calls)}")
        rows = identity_entries(state, eid)
        entry = rows[0] if rows else {}
        check("关态：保留 direct add_entry（source=entity_scan / quote 空）",
              len(rows) == 1
              and entry.get("source") == "entity_scan"
              and entry.get("content") == "李四"
              and entry.get("quote") == "",
              f"row={entry!r}")
        entity_scan._write_identity(state, eid, "李四", 4,
                                    mention="李四", narrative=narrative)
        check("关态幂等：重复写仍只有一条 identity",
              len(identity_entries(state, eid)) == 1)
    finally:
        fact_commit.commit = old_commit
        config.FACT_COMMIT_ENABLED = old_flag
        config.ENTITY_EVIDENCE_CHAIN = old_ev


# ============================================================
# 4. quote 不成立：拒绝、不猜、不写
# ============================================================
def test_quote_not_grounded_rejected() -> None:
    print("\n[4] quote 不成立（拒绝不猜）")
    old_flag = config.FACT_COMMIT_ENABLED
    old_ev = config.ENTITY_EVIDENCE_CHAIN
    old_commit = fact_commit.commit
    calls: list[tuple[tuple, dict, dict]] = []

    def spy(*args, **kwargs):
        res = old_commit(*args, **kwargs)
        calls.append((args, kwargs, res))
        return res

    config.FACT_COMMIT_ENABLED = True
    config.ENTITY_EVIDENCE_CHAIN = False
    fact_commit.commit = spy
    try:
        state = make_state()
        eid = add_npc(state, "赵六")
        entity_scan._write_identity(state, eid, "赵六", 5,
                                    mention="不在原文的称呼",
                                    narrative="赵六坐在桌边。")
        res = calls[0][2] if calls else {}
        rejected = res.get("rejected") or []
        check("mention 不在叙事：提交器拒绝且零 identity",
              len(calls) == 1
              and res.get("counts", {}).get("applied_assert") == 0
              and rejected
              and rejected[0].get("reason") == "quote_not_in_text"
              and identity_entries(state, eid) == [],
              f"rejected={rejected} entries={identity_entries(state, eid)!r}")

        # 证据链开态：mention 不在叙事 → 取不到逐字 evidence → 空 quote 被拒
        config.ENTITY_EVIDENCE_CHAIN = True
        eid2 = add_npc(state, "钱七")
        before = len(calls)
        entity_scan._write_identity(state, eid2, "钱七", 5,
                                    mention="原文没有",
                                    narrative="钱七在喝茶。")
        res2 = calls[before][2] if len(calls) > before else {}
        rejected2 = res2.get("rejected") or []
        check("evidence 取不到：空 quote 被拒绝且零 identity",
              len(calls) == before + 1
              and res2.get("counts", {}).get("applied_assert") == 0
              and rejected2
              and rejected2[0].get("reason") == "no_quote"
              and identity_entries(state, eid2) == [],
              f"rejected={rejected2} entries={identity_entries(state, eid2)!r}")

        # 证据链开态 + 原文有逐字片段：quote=evidence，提交成功
        eid3 = add_npc(state, "孙八")
        before = len(calls)
        entity_scan._write_identity(state, eid3, "孙八", 5,
                                    mention="孙八", narrative="孙八推开了门。")
        res3 = calls[before][2] if len(calls) > before else {}
        rows3 = identity_entries(state, eid3)
        entry3 = rows3[0] if rows3 else {}
        check("evidence 逐字成立：quote=evidence 片段且落 identity",
              res3.get("counts", {}).get("applied_assert") == 1
              and len(rows3) == 1
              and entry3.get("quote") == "孙八推开了门"
              and entry3.get("quote") in "孙八推开了门。",
              f"entry={entry3!r} rejected={res3.get('rejected')}")
    finally:
        fact_commit.commit = old_commit
        config.FACT_COMMIT_ENABLED = old_flag
        config.ENTITY_EVIDENCE_CHAIN = old_ev


# ============================================================
# 5. alias 不转：仍直写（零 commit 调用）
# ============================================================
def test_alias_stays_direct() -> None:
    print("\n[5] alias 不在本次收口（仍直写）")
    old_flag = config.FACT_COMMIT_ENABLED
    old_ev = config.ENTITY_EVIDENCE_CHAIN
    old_commit = fact_commit.commit
    calls: list[tuple[tuple, dict, dict]] = []

    def spy(*args, **kwargs):
        res = old_commit(*args, **kwargs)
        calls.append((args, kwargs, res))
        return res

    config.FACT_COMMIT_ENABLED = True
    config.ENTITY_EVIDENCE_CHAIN = False
    fact_commit.commit = spy
    try:
        state = make_state()
        target = add_npc(state, "老周")
        narrative = "周叔笑了笑。"
        report = entity_scan.apply_mentions(
            state, [_mention("周叔", alias_of="老周")],
            entity_scan.known_entities(state), round_no=6,
            narrative_text=narrative)
        row = _row(report, "周叔")
        aliases = [e for e in entity_model.list_entries(state, target)
                   if e.get("kind") == "alias"]
        check("alias 仍直写（action=alias_added、source=entity_scan）",
              row.get("action") == "alias_added"
              and len(aliases) == 1
              and aliases[0].get("content") == "周叔"
              and aliases[0].get("source") == "entity_scan",
              f"row={row!r} aliases={aliases!r}")
        check("alias 写入零 fact_commit 调用", len(calls) == 0,
              f"calls={len(calls)}")
    finally:
        fact_commit.commit = old_commit
        config.FACT_COMMIT_ENABLED = old_flag
        config.ENTITY_EVIDENCE_CHAIN = old_ev


def main() -> int:
    print("=" * 60)
    print("entity_scan identity 转 fact_commit · "
          "tests/test_entity_scan_identity_via_fact_commit.py")
    print("=" * 60)
    test_identity_via_commit_enabled()
    test_entity_id_not_crossed()
    test_identity_direct_when_disabled()
    test_quote_not_grounded_rejected()
    test_alias_stays_direct()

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
