# -*- coding: utf-8 -*-
"""HP 写点调用资格守卫（静态，2026-12-13）。

HP 的唯一写函数是 ``rules.set_hp``；本次让 ``apply_event`` 接入该写者后，
用静态测试锁住「谁有权调 set_hp」：

  · 扫描 ``coc/*.py`` 里的 ``set_hp(`` **调用**（AST，含 ``模块.set_hp(``）；
  · 只允许 3 个已登记文件：``trunk_tools.py``、``strict_commit.py``、
    ``event_apply.py``；
  · 其他文件调用 → FAIL，并列出 文件:行；
  · 全树 0 调用 → 也 FAIL（防文件名/路径漂移导致测试空转）；
  · ``event_apply.py`` 必须在扫描结果里（apply 走 owner 是本模块的核心不变量）。

运行：``python -X utf8 -B tests/test_hp_writers.py``

边界（不做）：
  · 不覆盖 ``getattr(rules, "set_hp")(...)`` 这类间接调用（AST 只认
    ``Name(id='set_hp')`` / ``Attribute(attr='set_hp')`` 直接调用）——
    由文档与代码评审补，不在本静态守卫内；
  · 不判断调用参数/语义，只看「有没有调」；
  · 是纯测试，生产路径不 import 它；删除即退场。
"""
from __future__ import annotations

import ast
import sys
import tempfile
from pathlib import Path

COC = Path(__file__).resolve().parents[1] / "coc"

# 已登记调用者（约定 2026-12-13）：工具写 / 严格提交结算 / 事件写入面。
ALLOWED = frozenset({
    "trunk_tools.py",
    "strict_commit.py",
    "event_apply.py",
})

# 定义文件（``def set_hp(...)``）不是调用；AST 只数 Call 节点，故无需排除：
# coc/rules_engine.py 是 HP 唯一写者的定义处，``def set_hp`` 不会计入调用。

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
    """返回 ``set_hp(`` 调用清单 [(文件名, 行号), ...]。"""
    calls: list[tuple[str, int]] = []
    for path in sorted(Path(coc_dir).glob("*.py")):
        # utf-8-sig：容忍 Windows 工具可能写入的 BOM，不把它误判成语法错误。
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _callee_name(node) == "set_hp":
                calls.append((path.name, node.lineno))
    return calls


def guard_problems(calls: list[tuple[str, int]]) -> list[str]:
    """把调用清单判成问题清单；空清单也算问题（防测试空转）。"""
    problems: list[str] = []
    if not calls:
        problems.append("coc/*.py 中没有任何 set_hp( 调用 —— 扫描空转")
    for fname, lineno in calls:
        if fname not in ALLOWED:
            problems.append("%s:%d 未登记，禁止调用 set_hp" % (fname, lineno))
    return problems


def test_registered_callers_only() -> None:
    calls = scan_calls(COC)
    problems = guard_problems(calls)
    seen = sorted({f for f, _ in calls})
    check("扫描到 set_hp 调用：%s" % (seen or "无"), bool(calls),
          "；".join(problems))
    check("调用者均为已登记模块（%d 处 / %d 文件）" % (len(calls), len(seen)),
          not problems, "\n" + "\n".join("    " + p for p in problems))
    check("apply 路径在扫描结果里（event_apply.py 必须调 set_hp）",
          "event_apply.py" in seen, "seen=%r" % (seen,))


def test_scanner_negative_and_edges() -> None:
    with tempfile.TemporaryDirectory() as td:
        coc = Path(td) / "coc"
        coc.mkdir()
        (coc / "trunk_tools.py").write_text(
            "def change_hp(rules, pc):\n    rules.set_hp(pc, 1)\n",
            encoding="utf-8")
        (coc / "rules_engine.py").write_text(
            "def set_hp(self, pc, new):\n    return new\n", encoding="utf-8")
        (coc / "doc_only.py").write_text(
            '"""说明：不要直接调 set_hp(x)。"""\n'
            "# set_hp(pc, 1) 只是注释\n"
            "VALUE = 'set_hp('\n", encoding="utf-8")
        (coc / "rogue_writer.py").write_text(
            "from coc import rules_engine\n"
            "def f(rules, pc):\n"
            "    rules_engine.set_hp(pc, 1)\n", encoding="utf-8")
        (coc / "indirect_getattr.py").write_text(
            "def f(rules, pc):\n"
            "    getattr(rules, 'set_hp')(pc, 1)\n", encoding="utf-8")
        calls = scan_calls(coc)
        problems = guard_problems(calls)
        check("别名调用 rules.set_hp( 被识别",
              ("trunk_tools.py", 2) in calls, "calls=%r" % (calls,))
        check("定义 / 文档字符串 / 注释 / 字符串里的 set_hp( 不算调用",
              all(f not in {"rules_engine.py", "doc_only.py"} for f, _ in calls),
              "calls=%r" % (calls,))
        check("getattr 间接调用不在覆盖内（约定边界）",
              all(f != "indirect_getattr.py" for f, _ in calls),
              "calls=%r" % (calls,))
        check("新增未登记调用者 → FAIL 并给出 文件:行",
              problems == ["rogue_writer.py:3 未登记，禁止调用 set_hp"],
              "problems=%r" % (problems,))
    check("空扫描 → FAIL（防测试空转）", bool(guard_problems([])),
          "guard_problems([]) 为空")


def main() -> int:
    print("HP 写点调用资格守卫：")
    test_registered_callers_only()
    test_scanner_negative_and_edges()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("结果：%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
