""" 标准测试运行器（目标树 tests/）。

用法（在目标树根目录）：
    python -B tests/run_all.py

口径：
- 启动时清一次目标树 logs/ 与 saves/ 下的运行时文件；测试之间不清场；
- 按文件名升序逐个起子进程跑 test_*.py；
- 每个子进程设置 PYTHONPATH=<目标树>/tests，使 tests/sitecustomize.py 生效
  （测试进程 observability 默认关，产品默认仍是 True）；
- 汇总全部 exit code；失败时打印失败文件与原始输出；
- 结束时验证 logs/ 与 saves/ 下无文件、目标树无 *.pyc / *.pyo / __pycache__，
  且无 artifacts（顶层 pc-move-* 目录、evals/out 文件）；
- 结果 JSON 输出到 stdout（不落目标树）。

不修改任何测试/产品/sitecustomize/guard 内容。
"""
from __future__ import annotations

import json
import locale
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"


def _clear_runtime_files(path: Path) -> None:
    """清 logs/ 或 saves/ 下的文件（保留空目录结构，避免动到树内既有空目录）。"""
    if not path.exists():
        return
    for child in path.rglob("*"):
        if child.is_file() or child.is_symlink():
            child.unlink()


def _hygiene() -> dict:
    logs = sorted(str(p) for p in (ROOT / "logs").rglob("*")
                  if p.is_file()) if (ROOT / "logs").exists() else []
    saves = sorted(str(p) for p in (ROOT / "saves").rglob("*")
                   if p.is_file()) if (ROOT / "saves").exists() else []
    pyc = sorted(str(p) for p in ROOT.rglob("*")
                 if p.name == "__pycache__" or p.suffix in (".pyc", ".pyo"))
    artifacts = []
    if ROOT.exists():
        for child in sorted(ROOT.iterdir(), key=lambda p: p.name):
            if child.is_dir() and child.name.startswith("pc-move-"):
                if any(p.is_file() for p in child.rglob("*")):
                    artifacts.append(str(child))
        out_dir = ROOT / "evals" / "out"
        if out_dir.exists():
            artifacts.extend(sorted(str(p) for p in out_dir.rglob("*")
                                    if p.is_file()))
    return {"logs": logs, "saves": saves, "pyc": pyc,
            "artifacts": artifacts}


def _child_env() -> dict:
    env = os.environ.copy()
    previous = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(TESTS) + (
        os.pathsep + previous if previous else ""
    )
    # 子进程（含测试内部再起的 python）都不得在目标树生成 __pycache__。
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _decode(data: bytes) -> str:
    if not data:
        return ""
    for encoding in ("utf-8", locale.getpreferredencoding(False), "gbk"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def main() -> int:
    test_files = sorted(TESTS.glob("test_*.py"), key=lambda p: p.name)

    # 启动时清一次 logs/saves；之后整轮测试不再逐文件清场。
    _clear_runtime_files(ROOT / "logs")
    _clear_runtime_files(ROOT / "saves")

    env = _child_env()
    results = []
    failures = []

    total = len(test_files)
    for index, test_file in enumerate(test_files, 1):
        proc = subprocess.run(
            [sys.executable, "-B", str(test_file)],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        output = _decode(proc.stdout or b"")
        ok = proc.returncode == 0
        results.append({
            "file": test_file.name,
            "returncode": proc.returncode,
        })
        print(f"[{index}/{total}] {test_file.name} exit={proc.returncode}")
        if not ok:
            failures.append({
                "file": test_file.name,
                "returncode": proc.returncode,
                "output": output,
            })

    for failure in failures:
        print()
        print("=" * 60)
        print(f"FAIL {failure['file']} exit={failure['returncode']}")
        print("-" * 60)
        print(failure["output"], end="" if failure["output"].endswith("\n") else "\n")
        print("=" * 60)

    hygiene = _hygiene()
    passed = sum(1 for item in results if item["returncode"] == 0)
    hygiene_ok = not (hygiene["logs"] or hygiene["saves"] or hygiene["pyc"]
                      or hygiene["artifacts"])

    print()
    print(f"TOTAL={total} PASSED={passed} FAILED={len(failures)}")
    print(f"HYGIENE logs={len(hygiene['logs'])} "
          f"saves={len(hygiene['saves'])} pyc={len(hygiene['pyc'])} "
          f"artifacts={len(hygiene['artifacts'])}")
    if not hygiene_ok:
        for key in ("logs", "saves", "pyc", "artifacts"):
            for item in hygiene[key]:
                print(f"LEFTOVER[{key}] {item}")

    summary = {
        "total": total,
        "passed": passed,
        "failed": len(failures),
        "hygiene": {
            "logs": len(hygiene["logs"]),
            "saves": len(hygiene["saves"]),
            "pyc": len(hygiene["pyc"]),
            "artifacts": len(hygiene["artifacts"]),
            "ok": hygiene_ok,
            "leftover": hygiene if not hygiene_ok else {},
        },
        "results": results,
        "failures": failures,
    }
    print("RESULTS_JSON " + json.dumps(summary, ensure_ascii=True))

    return 0 if (not failures and hygiene_ok) else 1


if __name__ == "__main__":
    sys.exit(main())
