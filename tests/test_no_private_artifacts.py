#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""开源守卫：发布树不得含私有产物、本机路径、真实密钥或邮箱。

禁止：
  · 文件：``.env``（精确名；``.env.example`` 放行）、``access_keys*``、
    ``*.pyc``、``*.bak*``；
  · 目录：``__pycache__/`` 一律禁止；``logs/``、``saves/`` 仅当**含文件**时禁止
    （空目录放行——引擎启动/冒烟会预创建这两个目录，空目录不是随包产物）；
    顶层 ``pc-move-*`` 运行目录仅当**含文件**时禁止（空目录放行）；
    ``evals/out/`` 仅当**含文件**时禁止（空目录放行，``evals/meta/`` 放行）；
  · 文本：本机绝对路径（C 盘用户目录 / E 盘工作区根）、真实 ``sk-`` key
    （全 x 占位放行）、邮箱。

本机路径、假 key、假邮箱在测试里全部用拼接构造，避免本文件自身成为泄露源。

运行：``python -B tests/test_no_private_artifacts.py``
退出码：0=通过；1=有违规（或内置负例/正例自检失败）。
"""

from __future__ import annotations

import fnmatch
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# ---------------------------------------------------------------- 规则定义
# 拼接构造：本文件也会被自己扫描，源文本里不能出现完整值。
_FAKE_KEY = "sk-" + "0123456789abcdef" + "0123456789abcdef"
_FAKE_PLACEHOLDER = "sk-" + "x" * 24
_C_USERS = "C:" + "\\Users" + "\\"
_E_ROOT = "E:" + "\\DS" + " DSH"

_HOST_PATH_RULES = (
    ("本机绝对路径（C 盘用户目录）", re.compile(r"C:[\\/]Users[\\/]", re.IGNORECASE)),
    ("本机绝对路径（E 盘工作区根）", re.compile(r"E:[\\/]DS DSH", re.IGNORECASE)),
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_REAL_KEY_RE = re.compile(r"sk-[A-Za-z0-9_-]{16,}")

_BAD_DIRS = {"__pycache__"}
_RUNTIME_DIRS = {"logs", "saves"}  # 仅含文件时违规；空目录放行
_PC_MOVE_PREFIX = "pc-move-"  # 仅顶层目录；仅含文件时违规；空目录放行
_EVALS_OUT_REL = "evals/out/"  # 仅含文件时违规；空目录放行；evals/meta/ 放行
_BAD_NAME_PREFIXES = ("access_keys",)
_BAD_NAME_GLOBS = ("*.pyc", "*.bak*")


class Violation:
    __slots__ = ("kind", "rel", "line", "note")

    def __init__(self, kind, rel, line, note):
        self.kind, self.rel, self.line, self.note = kind, rel, line, note

    def __str__(self):
        loc = self.rel if not self.line else "%s:%d" % (self.rel, self.line)
        return "[%s] %s（%s）" % (self.kind, loc, self.note)


def _is_placeholder_key(token: str) -> bool:
    """``sk-xxxx...``（主体全 x）是占位，不是真实 key。"""
    body = token[3:]
    return bool(body) and set(body.lower()) == {"x"}


def _bad_file_reason(name: str):
    low = name.lower()
    if low == ".env":
        return ".env（.env.example 才允许）"
    if any(low.startswith(p) for p in _BAD_NAME_PREFIXES):
        return "access_keys*"
    for pattern in _BAD_NAME_GLOBS:
        if fnmatch.fnmatch(low, pattern):
            return pattern
    return None


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _text_violations(text: str):
    """返回 [(kind, pos, note)]；note 不回显命中值，避免二次泄露。"""
    hits = []
    for kind, rx in _HOST_PATH_RULES:
        m = rx.search(text)
        if m:
            hits.append((kind, m.start(), "路径字样已脱敏"))
    m = _EMAIL_RE.search(text)
    if m:
        hits.append(("邮箱", m.start(), "邮箱已脱敏"))
    for m in _REAL_KEY_RE.finditer(text):
        token = m.group(0)
        if _is_placeholder_key(token):
            continue
        hits.append(("真实 sk- key", m.start(), "key 已脱敏（长度 %d）" % len(token)))
        break
    return hits


def _dir_contains_file(path: Path) -> bool:
    """目录树里是否存在文件；只有空目录（含空子目录）不算。"""
    for _dirpath, _dirnames, filenames in os.walk(path):
        if filenames:
            return True
    return False


def scan_tree(root: Path):
    """扫描一棵树，返回 Violation 列表。"""
    root = Path(root).resolve()
    violations = []
    seen = set()
    files_scanned = 0

    def add(kind, rel, line, note):
        key = (kind, rel, line)
        if key in seen:
            return
        seen.add(key)
        violations.append(Violation(kind, rel, line, note))

    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)

        # 不扫 .git；禁止目录记一次后剪枝。
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for d in list(dirnames):
            child = here / d
            rel = child.relative_to(root).as_posix() + "/"
            if d in _BAD_DIRS:
                add("禁止目录", rel, 0, d + "/ 不得进入发布树")
                dirnames.remove(d)
            elif d in _RUNTIME_DIRS:
                # 空 logs/、saves/ 放行（引擎会预创建）；有文件才算随包产物。
                if _dir_contains_file(child):
                    add("禁止目录", rel, 0,
                        d + "/ 含运行时文件，不得进入发布树（空目录放行）")
                dirnames.remove(d)
            elif here == root and d.startswith(_PC_MOVE_PREFIX):
                # 仅顶层 pc-move-* 运行目录；空目录放行，有文件才算随包产物。
                if _dir_contains_file(child):
                    add("禁止目录", rel, 0,
                        d + "/ 含运行产物文件，不得进入发布树（空目录放行）")
                dirnames.remove(d)
            elif rel == _EVALS_OUT_REL:
                # 仅 evals/out/；空目录放行，evals/meta/ 不在此规则内。
                if _dir_contains_file(child):
                    add("禁止目录", rel, 0,
                        "evals/out/ 含评估原始输出文件，不得进入发布树"
                        "（空目录放行；evals/meta/ 放行）")
                dirnames.remove(d)

        for name in filenames:
            path = here / name
            rel = path.relative_to(root).as_posix()
            files_scanned += 1

            reason = _bad_file_reason(name)
            if reason is not None:
                add("禁止文件", rel, 0, reason)
                continue

            try:
                if path.is_symlink() or not path.is_file():
                    continue
                data = path.read_bytes()
            except OSError:
                continue
            if b"\x00" in data[:8192]:
                continue
            text = data.decode("utf-8", errors="replace")
            for kind, pos, note in _text_violations(text):
                add(kind, rel, _line_of(text, pos), note)

    return files_scanned, violations


# ---------------------------------------------------------------- 负例/正例自检

def run_selfcheck() -> int:
    """内置负例必须红、正例必须绿；返回失败数。"""
    cases = [
        # (说明, 期望, 相对文件/目录, 内容)；内容为 None 表示只建空目录
        ("空 logs/ 目录", "green", "logs/", None),
        ("空 saves/ 目录", "green", "saves/", None),
        ("只含空子目录的 logs/", "green", "logs/sub/", None),
        ("logs/ 含文件", "red", "logs/x.txt", "x\n"),
        ("saves/ 含文件", "red", "saves/slot1.json", "{}\n"),
        ("空 pc-move-* 顶层目录", "green", "pc-move-sw-empty/", None),
        ("只含空子目录的 pc-move-* 顶层目录", "green",
         "pc-move-sw-empty/sub/", None),
        ("pc-move-* 顶层目录含文件", "red",
         "pc-move-sw-round-x/20260101.json", "{}\n"),
        ("无文件的 evals/out/", "green", "evals/out/", None),
        ("evals/out/ 含文件", "red", "evals/out/report.json", "{}\n"),
        ("evals/meta/ 含文件放行", "green", "evals/meta/run.meta.json", "{}\n"),
        ("__pycache__ 目录（空也不放行）", "red", "__pycache__/", None),
        (".env 文件", "red", ".env", "DEEPSEEK_API_KEY=" + _FAKE_KEY + "\n"),
        ("文本里的真 key", "red", "note.txt", "DEEPSEEK_API_KEY=" + _FAKE_KEY + "\n"),
        ("access_keys 文件", "red", "config/access_keys.txt", "invite\n"),
        ("*.bak 文件", "red", "main.py.bak-20260101", "backup\n"),
        ("*.pyc 文件", "red", "cache.pyc", "x\n"),
        ("C 盘绝对路径", "red", "note.txt", "p=" + _C_USERS + "someone\\x\n"),
        ("E 盘绝对路径", "red", "note.txt", "p=" + _E_ROOT + "\\release\n"),
        ("邮箱", "red", "note.txt", "mail=" + "owner" + "@" + "example" + ".com\n"),
        (".env.example 占位 key", "green", ".env.example",
         "DEEPSEEK_API_KEY=" + _FAKE_PLACEHOLDER + "\n"),
        ("干净文本", "green", "readme.txt", "hello\n"),
    ]

    fails = 0
    with tempfile.TemporaryDirectory(prefix="shenting_guard_") as td:
        base = Path(td)
        for i, (label, expect, rel, content) in enumerate(cases):
            case_root = base / ("case_%02d" % i)
            path = case_root / rel
            if content is None:
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")

            _n, found = scan_tree(case_root)
            if expect == "red":
                if found:
                    print("  [NEG-OK] %s -> %d 违规" % (label, len(found)))
                else:
                    fails += 1
                    print("  [NEG-BAD] %s -> 未报违规（守卫失效）" % label)
            else:
                if found:
                    fails += 1
                    print("  [GREEN-BAD] %s -> 误报 %d 处" % (label, len(found)))
                    for v in found:
                        print("      %s" % v)
                else:
                    print("  [GREEN-OK] %s" % label)
    return fails


# ---------------------------------------------------------------- 主流程

def main() -> int:
    print("== 开源守卫：私有产物 / 本机路径 / 密钥 / 邮箱 ==")
    print("扫描根目录: %s" % ROOT)
    print("")
    print("负例/正例自检:")
    selfcheck_fails = run_selfcheck()

    print("")
    print("扫描当前树:")
    files_scanned, violations = scan_tree(ROOT)
    for v in violations:
        print("  [VIOLATION] %s" % v)

    ok = (selfcheck_fails == 0 and not violations)
    print("")
    print("扫描文件: %d；违规项: %d" % (files_scanned, len(violations)))
    print("负例/正例自检失败: %d" % selfcheck_fails)
    print("RESULT: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


def test_no_private_artifacts():
    """pytest 入口：当前树必须干净，且内置负例必须能红。"""
    fails = run_selfcheck()
    _n, violations = scan_tree(ROOT)
    assert fails == 0, "守卫负例/正例自检失败 %d 项" % fails
    assert not violations, "发布树含私有产物/私密信息：\n" + "\n".join(
        str(v) for v in violations)


if __name__ == "__main__":
    sys.exit(main())
