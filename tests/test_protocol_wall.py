#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""协议墙 AST 检查（Phase 3 · 强制墙）。

扫描 ``coc/*.py``，找出绕过 ``ctx.ai`` / ``ctx.state`` 的"墙"：

  W1 assembler_inject     直接 ``assembler.inject(...)``（应走 ``ctx.ai.inject_context``）
  W2 assembler_write      直接 ``assembler`` 写操作（set_prompt / add_history / clear_history）
  W3 llm_stream_chat      直接 ``*.stream_chat(...)``（应走 ``ctx.ai``）
  W4 state_direct_write   直接 StateStore 写：自建 ``StateStore(...)``，或写 StateStore 私有成员
  W5 bus_write            直接总线写：``bus.add_constraint(...)`` / 改 ``pending_structured_requests``

处理策略（显式登记，不静默放行）：

  · ``FILE_ALLOW``：文件级白名单（历史合法内部面；按 文件+规则+处数 冻结，不是整文件放行）；
  · ``LEGACY``：冻结基线（coc 下既有直调，Phase 3 只冻结不改代码）；
  · 新文件 / 新函数 / 新调用 -> 红；同一冻结函数里多一处 -> 红（处数高于登记）；
  · 实际处数低于登记 -> 只提示（清理是好事），不判红。

W4 口径：经 ``ctx.state`` 公开方法（create_entity / update_entity / set_data / ...）写状态
**不算**绕墙——``ctx.state`` 本来就是 StateStore；只有"自建 StateStore"与"写私有成员"才算。

依据：``docs/PROTOCOL.md`` §3（规则 W1–W5 见本测试头注）。
运行：``python -B tests/test_protocol_wall.py``（退出码 0=无违规，1=有违规）。
"""

from __future__ import annotations

import ast
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COC_DIR = ROOT / "coc"

# ---------------------------------------------------------------- 规则定义

RULES = {
    "assembler_inject": "直接 assembler.inject（绕过 ctx.ai.inject_context）",
    "assembler_write": "直接 assembler 写操作（绕过引擎装配面）",
    "llm_stream_chat": "直接 llm.stream_chat（绕过 ctx.ai）",
    "state_direct_write": "直接 StateStore 写（自建 StateStore / 写私有成员）",
    "bus_write": "直接总线写（bus.add_constraint / pending_structured_requests）",
}

ASSEMBLER_WRITE_ATTRS = {
    "inject", "set_prompt", "add_history", "clear_history", "set_static",
}
BUS_MUTATORS = {"append", "extend", "clear", "pop", "setdefault", "update"}

# 文件级白名单：(file, rule) -> (冻结处数, 为什么允许)
# 只放行指定规则的指定处数；同一文件里的其它规则、或该规则多处长出 -> 红。
FILE_ALLOW = {
    ("assembly.py", "assembler_write"):
        (2, "装配根装载 reco/prompt（引擎内部面，不是总线模块）"),
    ("character_setup.py", "assembler_inject"):
        (4, "Engine 持有的 COC 创卡策略：无 ModuleContext / ctx.ai（PROTOCOL §3.4 退出条件）"),
    ("reviewer.py", "llm_stream_chat"):
        (1, "引擎侧程序服务：创卡审卡无会话、同请求同步聚合"),
    ("fact_checker.py", "llm_stream_chat"):
        (2, "引擎侧程序服务：每轮生成前核查，必须同请求同步拿判定"),
}

# 冻结基线：(file, qualname, rule) -> (处数, 为什么暂时例外 / 退出条件)
# 处数是 2026-12-11 基线实测值；只能减不能悄悄加（加 = 新绕墙 = 红）。
LEGACY = {
    ("adjudication.py", "_stream_text._run", "llm_stream_chat"):
        (1, "引擎侧程序服务：同步聚合，无 ModuleContext"),
    ("attr_gate.py", "_call_llm_classifier", "llm_stream_chat"):
        (1, "引擎侧程序服务：同步聚合，无 ModuleContext"),
    ("change_recheck.py", "_stream_text._run", "llm_stream_chat"):
        (1, "引擎侧程序服务：同步聚合，无 ModuleContext"),
    ("entity_brief.py", "_call_llm", "llm_stream_chat"):
        (1, "引擎侧程序服务：同步聚合，无 ModuleContext"),
    ("entity_claim.py", "_call_llm", "llm_stream_chat"):
        (1, "引擎侧程序服务：同步聚合，无 ModuleContext"),
    ("entity_coref.py", "_call_llm", "llm_stream_chat"):
        (1, "引擎侧程序服务：同步聚合，无 ModuleContext"),
    ("entity_intake.py", "_stream_text._run", "llm_stream_chat"):
        (1, "引擎侧程序服务：同步聚合，无 ModuleContext"),
    ("entity_scan.py", "EntityMentionScanner._call", "llm_stream_chat"):
        (1, "引擎侧程序服务：扫描器同步调用"),
    ("event_chain.py", "EventChainScanner._call", "llm_stream_chat"):
        (1, "模块内 helper 直调（历史例外）：待改 ctx.ai 或登记为程序服务"),
    ("fact_compare.py", "_stream_text._run", "llm_stream_chat"):
        (1, "引擎侧程序服务：同步聚合，无 ModuleContext"),
    ("fact_writeback.py", "_stream_text._run", "llm_stream_chat"):
        (1, "引擎侧程序服务：同步聚合，无 ModuleContext"),
    ("guards.py", "_check_discipline_hook", "llm_stream_chat"):
        (1, "引擎侧程序服务：轮末守卫同步复核"),
    ("location_verifier.py", "_call_llm", "llm_stream_chat"):
        (1, "引擎侧程序服务：每轮地点核对同步调用"),
    ("memory_recheck.py", "MemoryRecheck._stream_text._run", "llm_stream_chat"):
        (1, "模块内 helper 直调（历史例外）：待改 ctx.ai 或登记为程序服务"),
    ("npc_pool_generator.py", "NpcPoolGenerator._call", "llm_stream_chat"):
        (1, "模块内 helper 直调（历史例外）：待改 ctx.ai 或登记为程序服务"),
    ("pending_variant.py", "_stream_text._run", "llm_stream_chat"):
        (1, "引擎侧程序服务：同步聚合，无 ModuleContext"),
    ("reference_resolver.py", "_stream_text._run", "llm_stream_chat"):
        (1, "引擎侧程序服务：同步聚合，无 ModuleContext"),
    ("screenwriter.py", "Screenwriter._call_llm", "llm_stream_chat"):
        (1, "引擎侧程序服务：大纲/背景同步调用"),
    ("strict_commit.py", "_call_repair", "llm_stream_chat"):
        (1, "引擎侧程序服务：严格提交修补同步调用"),
}

# 私有成员名（StateStore 内部；写这些 = 绕过公开写面）
_STORE_PRIVATE = re.compile(
    r"(?:^|\.)(?:_?state|_?store)\._(?:data|entities|types|index|round|"
    r"sessions|audit|foundation|layers)$"
)
_PENDING = "pending_structured_requests"


class Site:
    """一条墙命中。"""

    __slots__ = ("file", "line", "rule", "qualname", "detail")

    def __init__(self, file, line, rule, qualname, detail):
        self.file, self.line, self.rule = file, line, rule
        self.qualname, self.detail = qualname, detail

    @property
    def key(self):
        return (self.file, self.qualname, self.rule)

    @property
    def label(self):
        return "coc/%s::%s [%s] %s" % (self.file, self.qualname, self.rule, self.detail)

    def __repr__(self):
        return "<Site %s:%s %s>" % (self.file, self.line, self.rule)


def _unparse(node) -> str:
    try:
        return ast.unparse(node)
    except Exception:  # noqa: BLE001 - 只做展示/匹配，失败退回空串
        return ""


def _last_id(expr) -> str:
    """表达式的最后一个标识符：``eng.assembler`` -> assembler。"""
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return expr.attr
    if isinstance(expr, ast.Call):
        return _last_id(expr.func)
    return ""


def _private_owner(expr) -> bool:
    return bool(_STORE_PRIVATE.search(_unparse(expr)))


def _qualname(node, parents) -> str:
    parts = []
    cur = node
    while cur in parents:
        cur = parents[cur]
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            parts.append(cur.name)
        elif isinstance(cur, ast.Lambda):
            parts.append("<lambda>")
    return ".".join(reversed(parts)) or "<module>"


def scan_source(name: str, source: str):
    """扫描一份源码，返回 [Site]（不套白名单/基线）。"""
    tree = ast.parse(source, filename=name)
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    out = []

    def add(node, rule, detail):
        out.append(Site(name, getattr(node, "lineno", 0), rule,
                        _qualname(node, parents), detail))

    for node in ast.walk(tree):
        # --- 调用面 ---
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute):
                attr, recv = func.attr, func.value
                if attr == "inject" and _last_id(recv) == "assembler":
                    add(node, "assembler_inject", "assembler.inject")
                elif attr in ASSEMBLER_WRITE_ATTRS and _last_id(recv) == "assembler":
                    add(node, "assembler_write", "assembler.%s" % attr)
                elif attr == "stream_chat":
                    add(node, "llm_stream_chat", "%s.stream_chat" % _unparse(recv))
                elif attr == "add_constraint" and _last_id(recv) in {"bus", "_bus"}:
                    add(node, "bus_write", "bus.add_constraint")
                elif attr in BUS_MUTATORS and _unparse(recv).endswith(_PENDING):
                    add(node, "bus_write", "%s.%s" % (_unparse(recv), attr))
                elif attr in BUS_MUTATORS and _private_owner(recv):
                    # state._data.update(...) / bus.pending_structured_requests.append(...)
                    rule = "bus_write" if _unparse(recv).endswith(_PENDING) else "state_direct_write"
                    add(node, rule, "%s.%s(...)" % (_unparse(recv), attr))
                elif attr == "StateStore":
                    add(node, "state_direct_write", "StateStore(...)")
            elif isinstance(func, ast.Name) and func.id == "StateStore":
                add(node, "state_direct_write", "StateStore(...)")

        # --- 私有成员写（属性赋值 / 下标赋值）---
        elif isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(node.ctx, ast.Store):
            if isinstance(node, ast.Attribute):
                owner = node.value
                target = "%s.%s" % (_unparse(owner), node.attr)
                if node.attr.startswith("_") and _last_id(owner) in {"state", "_state", "store", "_store"}:
                    add(node, "state_direct_write", "write %s" % target)
                if _unparse(owner).endswith(_PENDING):
                    add(node, "bus_write", "write %s" % target)
            else:
                owner = _unparse(node.value)
                if _STORE_PRIVATE.search(owner):
                    add(node, "state_direct_write", "write %s[...]" % owner)
                if owner.endswith(_PENDING):
                    add(node, "bus_write", "write %s[...]" % owner)

    # 去重（同一节点不会被两条规则同时命中，保留保险）
    seen, uniq = set(), []
    for site in out:
        k = (site.file, site.line, site.rule)
        if k not in seen:
            seen.add(k)
            uniq.append(site)
    return uniq


def evaluate(sites, check_stale=False):
    """套白名单/冻结基线。返回 (whitelisted, legacy_allowed, violations, stale)。"""
    counts = Counter(site.key for site in sites)
    rule_counts = Counter((site.file, site.rule) for site in sites)
    whitelisted, legacy_allowed, violations = [], [], []
    for site in sites:
        reg = FILE_ALLOW.get((site.file, site.rule))
        if reg is not None and rule_counts[(site.file, site.rule)] <= reg[0]:
            whitelisted.append(site)
            continue
        reg = LEGACY.get(site.key)
        if reg is not None and counts[site.key] <= reg[0]:
            legacy_allowed.append(site)
            continue
        violations.append(site)

    stale = []
    if check_stale:
        for key, (n, _why) in LEGACY.items():
            if counts.get(key, 0) < n:
                stale.append((key, n, counts.get(key, 0)))
    return whitelisted, legacy_allowed, violations, stale


def load_sources():
    if not COC_DIR.is_dir():
        raise SystemExit("找不到 coc 目录：%s" % COC_DIR)
    files = sorted(COC_DIR.glob("*.py"))
    if not files:
        raise SystemExit("coc 目录没有 .py 文件：%s" % COC_DIR)
    return {p.name: p.read_text(encoding="utf-8", errors="replace") for p in files}


# ---------------------------------------------------------------- 负例/正例

# (说明, 文件名, 源码, 期望红)
_CASES = [
    (
        "新文件直调 assembler.inject",
        "coc_new_module.py",
        'def hook(assembler):\n    assembler.inject("state", "x", priority=1, source="trunk")\n',
        True,
    ),
    (
        "新文件直调 llm.stream_chat",
        "coc_new_module.py",
        'async def call(llm):\n    async for ev in llm.stream_chat([], None):\n        pass\n',
        True,
    ),
    (
        "新文件自建 StateStore",
        "coc_new_module.py",
        'from engine.state_store import StateStore\nstore = StateStore()\n',
        True,
    ),
    (
        "新文件写 StateStore 私有成员",
        "coc_new_module.py",
        'def write(state):\n    state._data["x"] = 1\n',
        True,
    ),
    (
        "新文件直写总线待办",
        "coc_new_module.py",
        'def req(bus):\n    bus.pending_structured_requests.append({"module": "m"})\n',
        True,
    ),
    (
        "既有冻结函数里多一处 stream_chat",
        "adjudication.py",
        'def _stream_text():\n'
        '    async def _run(llm):\n'
        '        async for a in llm.stream_chat([], None):\n'
        '            pass\n'
        '        async for b in llm.stream_chat([], None):\n'
        '            pass\n',
        True,
    ),
    (
        "白名单不是整文件放行：character_setup 直调 LLM 仍红",
        "character_setup.py",
        'async def call(llm):\n    async for ev in llm.stream_chat([], None):\n        pass\n',
        True,
    ),
    (
        "白名单按处数冻结：reviewer 多一处 stream_chat 仍红",
        "reviewer.py",
        'async def a(self):\n'
        '    async for ev in self.llm.stream_chat([], None):\n'
        '        pass\n'
        'async def b(self):\n'
        '    async for ev in self.llm.stream_chat([], None):\n'
        '        pass\n',
        True,
    ),
    (
        "白名单不是整文件放行：reviewer 直调 assembler 仍红",
        "reviewer.py",
        'def hook(assembler):\n    assembler.inject("state", "x")\n',
        True,
    ),
    (
        "白名单正例：reviewer 的 stream_chat 放行",
        "reviewer.py",
        'async def review(self, llm):\n    async for ev in self.llm.stream_chat([], None):\n        pass\n',
        False,
    ),
    (
        "白名单正例：character_setup 的 assembler.inject 放行",
        "character_setup.py",
        'def hook(assembler):\n    assembler.inject("state", "x", priority=1, source="trunk")\n',
        False,
    ),
    (
        "正例：走 ctx.ai / ctx.state 公开方法不报",
        "coc_new_module.py",
        'def hook(ctx):\n'
        '    ctx.ai.inject_context("state", "x")\n'
        '    ctx.state.set_data("t", "k", 1, source="m")\n',
        False,
    ),
]


def run_negative_cases():
    red_ok = red_bad = green_ok = green_bad = 0
    for label, fname, src, expect_red in _CASES:
        sites = scan_source(fname, src)
        _w, _l, violations, _stale = evaluate(sites, check_stale=False)
        got_red = bool(violations)
        if expect_red:
            if got_red:
                red_ok += 1
                print("  [RED-OK] %s -> %d 违规" % (label, len(violations)))
            else:
                red_bad += 1
                print("  [RED-BAD] %s -> 未报违规（墙失效）" % label)
        else:
            if got_red:
                green_bad += 1
                print("  [GREEN-BAD] %s -> 误报 %d 处" % (label, len(violations)))
            else:
                green_ok += 1
                print("  [GREEN-OK] %s" % label)
    return red_ok, red_bad, green_ok, green_bad


# ---------------------------------------------------------------- 主流程

def collect():
    sources = load_sources()
    sites = []
    for name, src in sources.items():
        sites.extend(scan_source(name, src))
    return sources, sites


def main():
    print("== 协议墙 AST 检查（Phase 3 · 强制墙）==")
    print("扫描目录: %s" % COC_DIR)
    print("规则:")
    for rule, desc in RULES.items():
        print("  %-18s %s" % (rule, desc))

    sources, sites = collect()
    whitelisted, legacy_allowed, violations, stale = evaluate(sites, check_stale=True)

    print("")
    print("文件级白名单（按 文件+规则+处数 冻结；新增直调同样红）:")
    for (fname, rule), (n, why) in sorted(FILE_ALLOW.items()):
        print("  [%s] coc/%s x%d -- %s" % (rule, fname, n, why))

    print("")
    print("冻结基线（历史例外，只减不增）:")
    for (fname, qual, rule), (n, why) in sorted(LEGACY.items()):
        print("  [%s] coc/%s::%s x%d -- %s" % (rule, fname, qual, n, why))

    print("")
    print("== 结果 ==")
    print("扫描文件: %d；墙命中: %d 处（白名单 %d / 基线 %d / 违规 %d）"
          % (len(sources), len(sites), len(whitelisted), len(legacy_allowed), len(violations)))
    for site in violations:
        print("  [VIOLATION] %s" % site.label)
    for (fname, qual, rule), reg, actual in stale:
        print("  [STALE] coc/%s::%s [%s] 登记 %d 实际 %d（例外已减少，建议同步登记）"
              % (fname, qual, rule, reg, actual))

    print("")
    print("负例/正例自检:")
    red_ok, red_bad, green_ok, green_bad = run_negative_cases()

    ok = (not violations) and red_bad == 0 and green_bad == 0
    print("")
    print("负例（新绕墙）: %d/%d 红；正例/白名单: %d/%d 绿"
          % (red_ok, red_ok + red_bad, green_ok, green_ok + green_bad))
    print("RESULT: %s（违规 %d 处）" % ("PASS" if ok else "FAIL", len(violations)))
    return 0 if ok else 1


def test_wall():
    """pytest 入口：新绕墙必须红。"""
    _sources, sites = collect()
    _w, _l, violations, _stale = evaluate(sites, check_stale=True)
    assert not violations, "协议墙违规：\n" + "\n".join(v.label for v in violations)
    red_ok, red_bad, green_ok, green_bad = run_negative_cases()
    assert red_bad == 0 and green_bad == 0, "负例/正例自检失败"


if __name__ == "__main__":
    sys.exit(main())
