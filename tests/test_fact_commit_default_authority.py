# -*- coding: utf-8 -*-
"""事实写回/提交默认权威测试。

覆盖：
  1. 默认配置：FACT_WRITEBACK_ENABLED / FACT_COMMIT_ENABLED 均为 1；
  2. 显式 0 仍关（两个开关各自独立）；
  3. ADJUDICATION_ENABLED / FACT_COMPARE_ENABLED 默认仍关；
  4. 依赖检查：默认两开关满足写回提交调用点 + 事实表单写入口；
     写回或提交缺失时 Claim 单源启动断言拒绝。

运行：``python -X utf8 -B tests/test_fact_commit_default_authority.py``
只读配置与模块开关，不改源码/默认/状态。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SWITCHES = (
    "FACT_WRITEBACK_ENABLED",
    "FACT_COMMIT_ENABLED",
    "ADJUDICATION_ENABLED",
    "FACT_COMPARE_ENABLED",
    "FACT_WRITEBACK_OBJECTIVE",
    "CLAIM_TO_ENTRY_ENABLED",
)

PROBE_CODE = r"""
import json
import config
from coc import fact_writeback, fact_commit, fact_compare, adjudication
from coc import claim_to_entry

out = {
    "config": {
        "FACT_WRITEBACK_ENABLED": config.FACT_WRITEBACK_ENABLED,
        "FACT_COMMIT_ENABLED": config.FACT_COMMIT_ENABLED,
        "ADJUDICATION_ENABLED": config.ADJUDICATION_ENABLED,
        "FACT_COMPARE_ENABLED": config.FACT_COMPARE_ENABLED,
        "FACT_WRITEBACK_OBJECTIVE": config.FACT_WRITEBACK_OBJECTIVE,
        "CLAIM_TO_ENTRY_ENABLED": config.CLAIM_TO_ENTRY_ENABLED,
    },
    "enabled": {
        "fact_writeback": fact_writeback.enabled(),
        "fact_commit": fact_commit.enabled(),
        "fact_compare": fact_compare.enabled(),
        "adjudication": adjudication.enabled(),
        "claim_to_entry": claim_to_entry.enabled(),
    },
}
try:
    config.validate_claim_switch_matrix()
    out["validate"] = "ok"
except RuntimeError as exc:
    out["validate"] = "error: " + str(exc)
print(json.dumps(out, ensure_ascii=False))
"""

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def _probe(env_overrides: dict[str, str] | None = None) -> dict:
    env = dict(os.environ)
    for key in SWITCHES:
        env.pop(key, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    for key, value in (env_overrides or {}).items():
        env[key] = value
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-B", "-c", PROBE_CODE],
        cwd=str(ROOT), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120,
    )
    if proc.returncode != 0:
        return {"error": "exit=%s stderr=%s" % (
            proc.returncode, (proc.stderr or "").strip()[-300:])}
    lines = [line for line in (proc.stdout or "").splitlines() if line.strip()]
    if not lines:
        return {"error": "空输出"}
    try:
        return json.loads(lines[-1])
    except Exception as exc:
        return {"error": "JSON 解析失败：%s: %s" % (type(exc).__name__, exc)}


def test_defaults_on() -> None:
    data = _probe()
    cfg = data.get("config") or {}
    enabled = data.get("enabled") or {}
    check("默认：FACT_WRITEBACK_ENABLED=1",
          cfg.get("FACT_WRITEBACK_ENABLED") is True, str(data))
    check("默认：FACT_COMMIT_ENABLED=1",
          cfg.get("FACT_COMMIT_ENABLED") is True, str(data))
    check("默认：fact_writeback.enabled()=True",
          enabled.get("fact_writeback") is True, str(data))
    check("默认：fact_commit.enabled()=True",
          enabled.get("fact_commit") is True, str(data))


def test_explicit_zero_off() -> None:
    both = _probe({"FACT_WRITEBACK_ENABLED": "0", "FACT_COMMIT_ENABLED": "0"})
    cfg = both.get("config") or {}
    enabled = both.get("enabled") or {}
    check("显式 0：FACT_WRITEBACK_ENABLED=False",
          cfg.get("FACT_WRITEBACK_ENABLED") is False, str(both))
    check("显式 0：FACT_COMMIT_ENABLED=False",
          cfg.get("FACT_COMMIT_ENABLED") is False, str(both))
    check("显式 0：fact_writeback.enabled()/fact_commit.enabled()=False",
          enabled.get("fact_writeback") is False
          and enabled.get("fact_commit") is False, str(both))

    wb = _probe({"FACT_WRITEBACK_ENABLED": "0"})
    check("显式 WB=0 独立：WB=False 且 COMMIT 仍默认 True",
          (wb.get("config") or {}).get("FACT_WRITEBACK_ENABLED") is False
          and (wb.get("config") or {}).get("FACT_COMMIT_ENABLED") is True,
          str(wb))

    cm = _probe({"FACT_COMMIT_ENABLED": "0"})
    check("显式 COMMIT=0 独立：COMMIT=False 且 WB 仍默认 True",
          (cm.get("config") or {}).get("FACT_COMMIT_ENABLED") is False
          and (cm.get("config") or {}).get("FACT_WRITEBACK_ENABLED") is True,
          str(cm))


def test_adjudication_and_compare_default_off() -> None:
    data = _probe()
    cfg = data.get("config") or {}
    enabled = data.get("enabled") or {}
    check("默认：ADJUDICATION_ENABLED=False",
          cfg.get("ADJUDICATION_ENABLED") is False, str(data))
    check("默认：FACT_COMPARE_ENABLED=False",
          cfg.get("FACT_COMPARE_ENABLED") is False, str(data))
    check("默认：fact_compare.enabled()/adjudication.enabled()=False",
          enabled.get("fact_compare") is False
          and enabled.get("adjudication") is False, str(data))


def test_dependencies() -> None:
    base = _probe()
    check("依赖：默认配置通过 Claim 单源启动断言（无错配）",
          base.get("validate") == "ok", str(base))

    ok = _probe({
        "CLAIM_TO_ENTRY_ENABLED": "1",
        "FACT_WRITEBACK_OBJECTIVE": "0",
    })
    check("依赖：默认两开关满足 CLAIM 单源（WB=1 ∧ COMMIT=1）",
          (ok.get("enabled") or {}).get("claim_to_entry") is True
          and ok.get("validate") == "ok", str(ok))

    no_wb = _probe({
        "CLAIM_TO_ENTRY_ENABLED": "1",
        "FACT_WRITEBACK_OBJECTIVE": "0",
        "FACT_WRITEBACK_ENABLED": "0",
    })
    check("依赖：WB=0 时启动断言拒绝（无提交调用点）",
          str(no_wb.get("validate", "")).startswith("error:")
          and "FACT_WRITEBACK_ENABLED=0" in str(no_wb.get("validate", "")),
          str(no_wb))

    no_cm = _probe({
        "CLAIM_TO_ENTRY_ENABLED": "1",
        "FACT_WRITEBACK_OBJECTIVE": "0",
        "FACT_COMMIT_ENABLED": "0",
    })
    check("依赖：COMMIT=0 时启动断言拒绝（无唯一写入口）",
          str(no_cm.get("validate", "")).startswith("error:")
          and "FACT_COMMIT_ENABLED=0" in str(no_cm.get("validate", "")),
          str(no_cm))


def main() -> int:
    print("事实写回/提交默认权威测试：")
    test_defaults_on()
    test_explicit_zero_off()
    test_adjudication_and_compare_default_off()
    test_dependencies()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
