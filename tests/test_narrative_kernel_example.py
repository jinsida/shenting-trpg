# -*- coding: utf-8 -*-
"""Integration check for the standalone narrative_kernel example.

Only verifies that the example's own self-test and fake-LLM demo run to
completion (exit 0) and print their expected markers. It does not import the
example into the COC engine.

Run: ``python -B tests/test_narrative_kernel_example.py``
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_DIR = ROOT / "examples" / "narrative_kernel"
SELF_TEST = EXAMPLE_DIR / "test_narrative.py"
DEMO = EXAMPLE_DIR / "demo.py"

RESULTS: list[tuple[str, bool, str]] = []


def _configure_utf8_stdio() -> None:
    """Force UTF-8 stdout/stderr even on a legacy Windows code page."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def run_script(script: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # Leave the child on its default (possibly non-UTF-8) code page: the
    # scripts themselves must configure UTF-8 stdout/stderr.
    env.pop("PYTHONIOENCODING", None)
    env["PYTHONUTF8"] = "0"
    return subprocess.run(
        [sys.executable, "-B", str(script)],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )


def main() -> int:
    _configure_utf8_stdio()
    print("narrative kernel example integration:")

    check(
        "example files exist",
        SELF_TEST.is_file() and DEMO.is_file(),
        f"self_test={SELF_TEST.exists()} demo={DEMO.exists()}",
    )

    self_test = run_script(SELF_TEST)
    self_output = self_test.stdout + self_test.stderr
    passed_lines = self_output.count("[PASS]")
    check(
        "test_narrative.py exits 0",
        self_test.returncode == 0,
        self_output[-600:],
    )
    check(
        "test_narrative.py reports at least 12 passing assertions",
        passed_lines >= 12 and "[FAIL]" not in self_output,
        f"pass_lines={passed_lines} output={self_output[-300:]}",
    )

    demo = run_script(DEMO)
    demo_output = demo.stdout + demo.stderr
    check(
        "demo.py exits 0",
        demo.returncode == 0,
        demo_output[-600:],
    )
    check(
        "demo.py shows the stale anchor, no-evidence rejection, and unchanged state",
        "DEMO OK" in demo_output
        and "-> stale" in demo_output
        and "NoEvidence" in demo_output
        and "final state unchanged" in demo_output,
        demo_output[-400:],
    )

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
