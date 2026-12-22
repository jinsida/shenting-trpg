# -*- coding: utf-8 -*-
"""entity_scan alias 写入转 fact_commit 测试


覆盖：
  1. FACT_COMMIT_ENABLED=1：apply_mentions 的 alias（alias_of 路径）走
     fact_commit.commit_alias；source/quote/round 字段与旧直写同值；
  2. commit_alias 只调 entity_model.add_entry("alias")，字段原样透传；
  3. FACT_COMMIT_ENABLED=0：保留 direct add_entry 旧路径（零 commit_alias 调用）；
  4. 拒绝语义不变：空 / 过长 / 名字或别名重复 / 别名数上限 → 不写、
     不调 commit_alias。

运行：``python -X utf8 -B tests/test_entity_scan_alias_via_fact_commit.py``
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


def alias_entries(state: StateStore, entity_id: str) -> list[dict]:
    return [e for e in entity_model.list_entries(state, entity_id)
            if e.get("kind") == "alias"]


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


def _arg(args, kwargs, idx, name):
    """按位置/关键字取一次调用的参数（兼容两种传法）。"""
    if name in kwargs:
        return kwargs[name]
    return args[idx] if len(args) > idx else None


# ============================================================
# 1. 开态：apply_mentions 的 alias 走 fact_commit.commit_alias
# ============================================================
def test_alias_via_commit_enabled() -> None:
    print("\n[1] alias 写入（FACT_COMMIT_ENABLED=1）")
    old_flag = config.FACT_COMMIT_ENABLED
    old_ca = fact_commit.commit_alias
    calls: list[tuple[tuple, dict, dict]] = []

    def spy(*args, **kwargs):
        res = old_ca(*args, **kwargs)
        calls.append((args, kwargs, res))
        return res

    config.FACT_COMMIT_ENABLED = True
    fact_commit.commit_alias = spy
    try:
        state = make_state()
        target = add_npc(state, "老周")
        narrative = "周叔笑了笑。"
        report = entity_scan.apply_mentions(
            state, [_mention("周叔", alias_of="老周")],
            entity_scan.known_entities(state), round_no=6,
            narrative_text=narrative)
        row = _row(report, "周叔")

        check("开态：调用 fact_commit.commit_alias 一次", len(calls) == 1,
              f"calls={len(calls)}")
        if calls:
            args, kwargs, res = calls[0]
            check("commit_alias 入参：entity_id/alias/quote/round/source",
                  _arg(args, kwargs, 1, "entity_id") == target
                  and _arg(args, kwargs, 2, "alias") == "周叔"
                  and _arg(args, kwargs, 3, "quote") == "周叔"
                  and _arg(args, kwargs, 4, "round_no") == 6
                  and _arg(args, kwargs, 5, "source") == "entity_scan",
                  f"args={args!r} kwargs={kwargs!r}")
        else:
            check("commit_alias 入参：entity_id/alias/quote/round/source",
                  False, "no call")

        entries = alias_entries(state, target)
        entry = entries[0] if entries else {}
        check("报告：action=alias_added / aliases 记一行 / counts.llm_alias=1",
              row.get("action") == "alias_added"
              and report.get("aliases") == [{"entity_id": target, "alias": "周叔"}]
              and report.get("counts", {}).get("llm_alias") == 1,
              f"row={row!r} aliases={report.get('aliases')!r}")
        check("条目：kind=alias / content=周叔 / quote=周叔 / source=entity_scan / round=6",
              len(entries) == 1
              and entry.get("kind") == "alias"
              and entry.get("content") == "周叔"
              and entry.get("quote") == "周叔"
              and entry.get("source") == "entity_scan"
              and entry.get("source_type") == ""
              and entry.get("round") == 6,
              f"entries={entries!r}")
    finally:
        fact_commit.commit_alias = old_ca
        config.FACT_COMMIT_ENABLED = old_flag


# ============================================================
# 2. commit_alias 只调 entity_model.add_entry("alias")
# ============================================================
def test_commit_alias_only_calls_add_entry() -> None:
    print("\n[2] commit_alias 只调 entity_model.add_entry('alias')")
    old_add = entity_model.add_entry
    calls: list[tuple[tuple, dict, dict]] = []

    def spy(*args, **kwargs):
        res = old_add(*args, **kwargs)
        calls.append((args, kwargs, res))
        return res

    entity_model.add_entry = spy
    try:
        state = make_state()
        target = add_npc(state, "老周")
        res = fact_commit.commit_alias(
            state, target, "周叔", quote="原文片段",
            round_no=7, source="entity_scan")
        check("commit_alias -> entity_model.add_entry 一次",
              len(calls) == 1, f"calls={len(calls)}")
        if calls:
            args, kwargs, _entry = calls[0]
            check("add_entry 入参：kind='alias' / content / quote / source / round",
                  _arg(args, kwargs, 1, "entity_id") == target
                  and _arg(args, kwargs, 2, "kind") == "alias"
                  and _arg(args, kwargs, 3, "content") == "周叔"
                  and _arg(args, kwargs, 4, "quote") == "原文片段"
                  and _arg(args, kwargs, 5, "source") == "entity_scan"
                  and _arg(args, kwargs, 6, "round") == 7,
                  f"args={args!r} kwargs={kwargs!r}")
        else:
            check("add_entry 入参：kind='alias' / content / quote / source / round",
                  False, "no call")
        entries = alias_entries(state, target)
        entry = entries[0] if entries else {}
        check("返回条目与落库条目一致（quote/source/round 原样）",
              len(entries) == 1
              and bool(res)
              and res.get("kind") == "alias"
              and res.get("content") == "周叔"
              and entry.get("quote") == "原文片段"
              and entry.get("source") == "entity_scan"
              and entry.get("round") == 7,
              f"res={res!r} entries={entries!r}")
    finally:
        entity_model.add_entry = old_add


# ============================================================
# 3. 开关 0：保留 direct 路径
# ============================================================
def test_alias_direct_when_disabled() -> None:
    print("\n[3] alias 写入（FACT_COMMIT_ENABLED=0）")
    old_flag = config.FACT_COMMIT_ENABLED
    old_ca = fact_commit.commit_alias
    calls: list[tuple[tuple, dict, dict]] = []

    def spy(*args, **kwargs):
        res = old_ca(*args, **kwargs)
        calls.append((args, kwargs, res))
        return res

    config.FACT_COMMIT_ENABLED = False
    fact_commit.commit_alias = spy
    try:
        state = make_state()
        target = add_npc(state, "老周")
        narrative = "周叔笑了笑。"
        report = entity_scan.apply_mentions(
            state, [_mention("周叔", alias_of="老周")],
            entity_scan.known_entities(state), round_no=8,
            narrative_text=narrative)
        row = _row(report, "周叔")
        entries = alias_entries(state, target)
        entry = entries[0] if entries else {}
        check("关态：零 commit_alias 调用", len(calls) == 0,
              f"calls={len(calls)}")
        check("关态：保留 direct add_entry（source=entity_scan / quote / round 同旧）",
              row.get("action") == "alias_added"
              and len(entries) == 1
              and entry.get("content") == "周叔"
              and entry.get("quote") == "周叔"
              and entry.get("source") == "entity_scan"
              and entry.get("source_type") == ""
              and entry.get("round") == 8,
              f"row={row!r} entries={entries!r}")
    finally:
        fact_commit.commit_alias = old_ca
        config.FACT_COMMIT_ENABLED = old_flag


# ============================================================
# 4. 拒绝语义不变（空 / 过长 / 重复 / 上限）
# ============================================================
def test_alias_reject_semantics_unchanged() -> None:
    print("\n[4] 拒绝语义不变")
    old_flag = config.FACT_COMMIT_ENABLED
    old_ca = fact_commit.commit_alias
    calls: list[tuple[tuple, dict, dict]] = []

    def spy(*args, **kwargs):
        res = old_ca(*args, **kwargs)
        calls.append((args, kwargs, res))
        return res

    config.FACT_COMMIT_ENABLED = True
    fact_commit.commit_alias = spy
    try:
        state = make_state()
        target = add_npc(state, "老周")

        bad_empty = entity_scan._write_alias(state, target, "", "q", 9)
        bad_long = entity_scan._write_alias(state, target, "长" * 21, "q", 9)
        bad_name = entity_scan._write_alias(state, target, "老周", "q", 9)
        check("拒绝：空 / 过长 / 与名字相同 → False 且零写入、零 commit_alias 调用",
              bad_empty is False and bad_long is False and bad_name is False
              and len(calls) == 0 and alias_entries(state, target) == [],
              f"empty={bad_empty} long={bad_long} name={bad_name} calls={len(calls)}")

        ok1 = entity_scan._write_alias(state, target, "周叔", "q", 9)
        dup = entity_scan._write_alias(state, target, "周叔", "q", 9)
        check("成功写入一条；重复别名被拒（已知）且不重复调 commit_alias",
              ok1 is True and dup is False
              and len(calls) == 1
              and len(alias_entries(state, target)) == 1,
              f"ok1={ok1} dup={dup} calls={len(calls)} "
              f"entries={alias_entries(state, target)!r}")

        entity_scan._write_alias(state, target, "老周头", "q", 9)
        entity_scan._write_alias(state, target, "周老头", "q", 9)
        over = entity_scan._write_alias(state, target, "周老四", "q", 9)
        check("上限：已有 3 个别名后第 4 个被拒、零写入、不调 commit_alias",
              over is False and len(calls) == 3
              and len(alias_entries(state, target)) == 3,
              f"over={over} calls={len(calls)} "
              f"entries={len(alias_entries(state, target))}")
    finally:
        fact_commit.commit_alias = old_ca
        config.FACT_COMMIT_ENABLED = old_flag


def main() -> int:
    print("=" * 60)
    print("entity_scan alias 转 fact_commit · "
          "tests/test_entity_scan_alias_via_fact_commit.py")
    print("=" * 60)
    test_alias_via_commit_enabled()
    test_commit_alias_only_calls_add_entry()
    test_alias_direct_when_disabled()
    test_alias_reject_semantics_unchanged()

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
