# -*- coding: utf-8 -*-
"""评测臂开关权威测试：default / current / ref 显式开关，current 不依赖 config 默认。

``evals/run_long_120.py``）：
  1. ``ARMS`` 含 current，顺序 prompt / fc / default / current / ref；
  2. default 五目标开关全 0；current 显式 FACT_WRITEBACK/FACT_COMMIT=1，
     ADJUDICATION/SCENE_SCOPED/LOC_INTENT=0；ref 五目标全 1；
     COC_STAGE_PIPELINE / STATE_OWNER_* 在任何引擎臂都关；
  3. ``_prepare_engine_env`` 对 All switches 显式写 ``"1"`` / ``"0"``，
     覆盖外部已有 env；import config 后的实际开关与权威一致；
  4. current 不依赖 config 默认：把 config.py 的五开关默认值整体翻转后
     （临时副本，不改源文件），current 臂实际开关仍与权威一致；
  5. ``--arm current --dry-run`` 可跑（未联网，退出码 0）。

运行：``python -B tests/test_eval_arms_authority.py``
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(EVALS) not in sys.path:
    sys.path.insert(0, str(EVALS))

import run_long_120 as harness  # noqa: E402

WB = "FACT_WRITEBACK_ENABLED"
COMMIT = "FACT_COMMIT_ENABLED"
ADJ = "ADJUDICATION_ENABLED"
SCENE = "SCENE_SCOPED_ENTITIES"
LOC = "LOC_INTENT_PIPELINE"
R5 = (WB, COMMIT, ADJ, SCENE, LOC)
EXTRA = ("COC_STAGE_PIPELINE", "STATE_OWNER_AUDIT", "STATE_OWNER_ENFORCE")
ALL = R5 + EXTRA

# 独立写死的权威期望（不从 run_long_120 反算，避免「实现即标准」）。
EXPECTED = {
    "default": {name: False for name in ALL},
    "current": {name: (name in (WB, COMMIT)) for name in ALL},
    "ref": {name: (name in R5) for name in ALL},
}

_PROBE = r'''
import json, os, re, shutil, sys, tempfile, traceback

root, evals_dir, arm, out_path, flip = sys.argv[1:6]
payload = {}
try:
    for p in (evals_dir, root):
        if p not in sys.path:
            sys.path.insert(0, p)
    import run_long_120 as harness
    switch_names = list(harness.ALL_SWITCHES)
    expected = harness._arm_expected_switches(arm)
    # 先把外部 env 设为「全部与期望相反」，模拟被污染的 shell / 旧 .env。
    for name in switch_names:
        os.environ[name] = "0" if expected[name] else "1"
    settings = {
        "api_key": "", "base_url": "http://127.0.0.1:1", "model": "stub",
        "temperature": 0.0, "max_tokens": 1, "timeout": 1,
    }
    harness._prepare_engine_env(arm, settings)
    payload["env_values"] = {n: os.environ.get(n) for n in switch_names}
    if flip == "1":
        # 临时副本翻转 config.py 五开关默认值（不改源文件；用完即删）。
        with tempfile.TemporaryDirectory(prefix="eval-arms-config-",
                                         ignore_cleanup_errors=True) as tmpdir:
            src = os.path.join(root, "config.py")
            dst = os.path.join(tmpdir, "config.py")
            with open(src, "r", encoding="utf-8") as fh:
                text = fh.read()
            pat = re.compile(
                r'(_env_flag\("(?:' + "|".join(harness.R5_SWITCHES) + r')", ")([01])("\))'
            )
            text, n = pat.subn(
                lambda m: m.group(1) + ("0" if m.group(2) == "1" else "1") + m.group(3),
                text,
            )
            payload["flipped_defaults"] = n
            with open(dst, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            sys.path.insert(0, tmpdir)
            import config
            payload["values"] = {n: bool(getattr(config, n, False)) for n in switch_names}
    else:
        import config
        payload["values"] = {n: bool(getattr(config, n, False)) for n in switch_names}
except BaseException:
    payload["error"] = traceback.format_exc()
with open(out_path, "w", encoding="utf-8") as fh:
    fh.write(json.dumps(payload, ensure_ascii=False))
'''


RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    if ok:
        print(f"  [PASS] {name}")
    else:
        print(f"  [FAIL] {name}" + (f" | {detail}" if detail else ""))


def probe_arm(arm: str, tmpdir: str, flip: bool = False) -> dict:
    out_path = os.path.join(tmpdir, f"probe-{arm}-{'flip' if flip else 'raw'}.json")
    env = {k: v for k, v in os.environ.items() if k not in ALL}
    try:
        proc = subprocess.run(
            [sys.executable, "-B", "-c", _PROBE, str(ROOT), str(EVALS), arm,
             out_path, "1" if flip else "0"],
            cwd=str(ROOT), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=180,
        )
        if not os.path.exists(out_path):
            return {"error": f"子进程未产出探针文件，退出码 {proc.returncode}"}
    except Exception as exc:  # noqa: BLE001 - 把原因带回去
        return {"error": f"{type(exc).__name__}: {exc}"}
    try:
        with open(out_path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


def dry_run_current(tmpdir: str) -> tuple[int, str]:
    out_path = os.path.join(tmpdir, "dry-current.log")
    env = {k: v for k, v in os.environ.items() if k not in ALL}
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    with open(out_path, "w", encoding="utf-8", newline="\n") as out:
        try:
            proc = subprocess.run(
                [sys.executable, "-B", str(EVALS / "run_long_120.py"),
                 "--arm", "current", "--dry-run"],
                cwd=str(ROOT), env=env, stdout=out, stderr=subprocess.STDOUT,
                timeout=180,
            )
            rc = proc.returncode
        except Exception as exc:  # noqa: BLE001
            rc = 99
            out.write(f"{type(exc).__name__}: {exc}\n")
    with open(out_path, "r", encoding="utf-8", errors="replace") as fh:
        return rc, fh.read()


def main() -> int:
    print("评测臂开关权威（default / current / ref + current 不依赖 config 默认）：")

    check("ARMS 含 current，顺序 prompt/fc/default/current/ref",
          tuple(harness.ARMS) == ("prompt", "fc", "default", "current", "ref"),
          f"got={harness.ARMS!r}")
    check("ARM_LABEL 含 current；prompt/fc 文案不变",
          harness.ARM_LABEL.get("current")
          and harness.ARM_LABEL.get("prompt") == "prompt-only（无工具 / 无状态）"
          and harness.ARM_LABEL.get("fc") == "function-calling（5 工具 + 固定种子，无引擎）",
          f"current={harness.ARM_LABEL.get('current')!r}")

    for arm in ("default", "current", "ref"):
        got = harness._arm_expected_switches(arm)
        check(f"{arm} 期望开关与权威一致（五目标 + 占位/退役）",
              got == EXPECTED[arm], f"got={got!r}")

    with tempfile.TemporaryDirectory(prefix="eval-arms-",
                                     ignore_cleanup_errors=True) as tmp:
        for arm in ("default", "current", "ref"):
            probe = probe_arm(arm, tmp)
            if probe.get("error"):
                check(f"{arm} 显式 env + import config 实际开关一致", False, probe["error"])
                continue
            env_values = probe.get("env_values") or {}
            want_env = {n: ("1" if EXPECTED[arm][n] else "0") for n in ALL}
            check(f"{arm} 显式 env（全部写入 0/1，覆盖外部污染 env）",
                  env_values == want_env, f"got={env_values!r}")
            values = probe.get("values") or {}
            check(f"{arm} import config 后实际开关与权威一致",
                  values == EXPECTED[arm], f"got={values!r}")

        probe = probe_arm("current", tmp, flip=True)
        if probe.get("error"):
            check("current 不依赖 config 默认（五开关默认翻转后仍一致）",
                  False, probe["error"])
        elif probe.get("flip_error"):
            check("current 不依赖 config 默认（五开关默认翻转后仍一致）",
                  False, probe["flip_error"])
        else:
            values = probe.get("values") or {}
            check("current 不依赖 config 默认（五开关默认翻转后仍一致）",
                  probe.get("flipped_defaults") == len(R5) and values == EXPECTED["current"],
                  f"flipped={probe.get('flipped_defaults')!r} got={values!r}")

        rc, log = dry_run_current(tmp)
        check("--arm current --dry-run 退出码 0 且打印 current 期望",
              rc == 0 and "[dry] 臂=current" in log,
              f"rc={rc} log={log[-800:]}")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
