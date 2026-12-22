# -*- coding: utf-8 -*-
"""placement 写点调用资格守卫（静态，2026-12-13）。

P0 冻结：`set_placement` 是 placement 的唯一写者，但调用方未登记。
本测试扫描 `coc/*.py` 里的 `set_placement(` 调用（AST，含 `模块.set_placement(`），
只允许 7 个已登记模块调用；定义文件 entity_model.py 排除。

2026-12-13 item 拆分：`item_appeared` 在 apply 内用 `set_placement` 把物品归到
当前场景，`event_apply.py` 因此成为第 5 个登记调用者（申报 `item-test-close-20261213`）。

 item owner：`coc/trunk_tools.py::_claim_item_owner` 用
`set_placement(owner_kind="holder", owner_id=pc)` 把已获得物品转随身
（`trunk_tools.py:144`），因此登记为第 6 个调用者。

 drop：`coc/drop_intent.py::handle_drop` 用
`entity_model.set_placement(owner_kind="scene", owner_id=scene_id, scene_id=scene_id)`
把放下的物品归回当前场景（`drop_intent.py:344`，与 `inventory.remove` 同一事务），
因此登记为第 7 个调用者。

运行：``python -X utf8 -B tests/test_placement_writers.py``

不变量：
  1. 调用者 ∈ {entity_scan, place_tree, scene_graph, structured_extraction,
     event_apply, trunk_tools, drop_intent}；
  2. 扫描结果非空（防文件名/路径漂移导致测试空转）；
  3. 未登记文件 → FAIL，并列出 文件:行。
"""
from __future__ import annotations

import ast
import sys
import tempfile
from pathlib import Path

COC = Path(__file__).resolve().parents[1] / "coc"

# 已登记调用者（约定 2026-12-13；event_apply 于 item 拆分同日登记；
ALLOWED = frozenset({
    "entity_scan.py",
    "place_tree.py",
    "scene_graph.py",
    "structured_extraction.py",
    "event_apply.py",
    "trunk_tools.py",
    "drop_intent.py",
})

# 定义文件：`def set_placement(...)` 不是调用。
DEFINERS = frozenset({"entity_model.py"})

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name + ("" if ok else "  " + detail))


def _callee_name(node: ast.Call) -> str | None:
    fn = node.func
    if isinstance(fn, ast.Name):
        return fn.id
    if isinstance(fn, ast.Attribute):
        return fn.attr
    return None


def scan_calls(coc_dir: Path) -> list[tuple[str, int]]:
    """返回 [(文件名, 行号), ...]；定义文件整体跳过。"""
    calls: list[tuple[str, int]] = []
    for path in sorted(Path(coc_dir).glob("*.py")):
        if path.name in DEFINERS:
            continue
        # utf-8-sig：容忍 Windows 工具可能写入的 BOM，不把它误判成语法错误。
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _callee_name(node) == "set_placement":
                calls.append((path.name, node.lineno))
    return calls


def guard_problems(calls: list[tuple[str, int]]) -> list[str]:
    """把调用清单判成问题清单；空清单也算问题（防测试空转）。"""
    problems: list[str] = []
    if not calls:
        problems.append("coc/*.py 中没有任何 set_placement( 调用 —— 扫描空转")
    for fname, lineno in calls:
        if fname not in ALLOWED:
            problems.append("%s:%d 未登记，禁止调用 set_placement" % (fname, lineno))
    return problems


def test_registered_callers_only() -> None:
    calls = scan_calls(COC)
    problems = guard_problems(calls)
    seen = sorted({f for f, _ in calls})
    check("扫描到 set_placement 调用：%s" % (seen or "无"), bool(calls),
          "；".join(problems))
    check("调用者均为已登记模块（%d 处 / %d 文件）" % (len(calls), len(seen)),
          not problems, "\n" + "\n".join("    " + p for p in problems))


def test_scanner_negative_and_edges() -> None:
    with tempfile.TemporaryDirectory() as td:
        coc = Path(td) / "coc"
        coc.mkdir()
        (coc / "entity_scan.py").write_text(
            "def f(em):\n    em.set_placement(1)\n", encoding="utf-8")
        (coc / "entity_model.py").write_text(
            "def set_placement(state):\n    return state\n", encoding="utf-8")
        (coc / "doc_only.py").write_text(
            '"""说明：不要直接调 set_placement(x)。"""\n'
            "# set_placement(state, ...) 只是注释\n"
            "VALUE = 'set_placement('\n", encoding="utf-8")
        (coc / "rogue_writer.py").write_text(
            "from coc import entity_model\n"
            "def f(state):\n"
            "    entity_model.set_placement(state, 'x')\n", encoding="utf-8")
        calls = scan_calls(coc)
        problems = guard_problems(calls)
        check("别名调用 em.set_placement( 被识别",
              ("entity_scan.py", 2) in calls, "calls=%r" % (calls,))
        check("定义文件 / 文档字符串 / 注释里的 set_placement( 不算调用",
              all(f not in {"entity_model.py", "doc_only.py"} for f, _ in calls),
              "calls=%r" % (calls,))
        check("新增未登记调用者 → FAIL 并给出 文件:行",
              problems == ["rogue_writer.py:3 未登记，禁止调用 set_placement"],
              "problems=%r" % (problems,))
    check("空扫描 → FAIL（防测试空转）", bool(guard_problems([])),
          "guard_problems([]) 为空")


def main() -> int:
    print("placement 写点调用资格守卫：")
    test_registered_callers_only()
    test_scanner_negative_and_edges()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("结果：%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
