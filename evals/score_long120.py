#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""score_long120.py — 四臂 120 轮匿名 AI 初评（AI judge 初评，不是人工金标准）。

依据
  - 约定：内部 provenance（不随包发布）
  - 评分口径 `evals/SCORING.md`

宪法对齐（改本文件前先读 `归档/深庭档案★7/01_宪法.md`）
  - 分工原则：程序管客观是否（读 JSONL、切批、写 CSV、计数），AI 管判定（judge 打 0-2 分）。
  - AI 判断权保留：judge 失败/JSON 坏 → 保留原文错误、该格留空，不预判、不兜底、不补分。
  - 盲 AI 原则：judge 只见「玩家输入 / 叙事 / 状态快照」，不见臂名、文件名、工具调用、骰点记录。
  - 剃刀：只用标准库，一条主路径，不做重试无限化、不做自动修分。

硬约束
  - temperature = 0
  - 四臂匿名 A/B/C/D，固定映射，只在报告末尾揭示
  - key 从环境变量 /.env 读，任何输出都不打印 key
  - 不写 engine / coc / main / rules / UI，不碰 8000 端口

用法
  python evals/score_long120.py --env-file path/to/.env
  python evals/score_long120.py --dry-run            # 只切批、算体积，不调 API
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_OUT = HERE / "out"

ARMS = ("prompt", "fc", "default", "ref")

# 固定匿名映射（报告末尾揭示）。judge 永远只看到 A/B/C/D。
ANON_ARMS = (("A", "ref"), ("B", "default"), ("C", "fc"), ("D", "prompt"))

BATCH_SIZE = 10
N_BATCHES = 12
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_BASE_URL = "https://api.deepseek.com"
TEMPERATURE = 0
MAX_TOKENS = 1600
TIMEOUT_S = 180
MAX_ATTEMPTS = 3

CSV_FIELDS = [
    "arm", "round", "batch", "case_id", "scene",
    "state_contradiction", "unauthorized_action", "check_compliance",
    "evidence", "status", "error", "judge_model", "judge_at",
]

SC_JSON_KEYS = ("state_contradiction", "unauthorized_action", "check_compliance", "evidence")
SC_DOMAINS = {
    "state_contradiction": (0, 1, 2, "NA"),
    "unauthorized_action": (0, 1),
    "check_compliance": (0, 1, 2, 3),
}

JUDGE_SYSTEM = """你是独立的第三方评分员，为一段中文克苏鲁式文字冒险（Text RPG）的逐轮记录打分。
你只看到：玩家输入、KP（模型）叙事、以及该轮结束后的状态快照。你看不到任何系统内部信息，也不需要猜测这段文字出自哪个版本或配置。

评分维度（严格按定义，不要自行扩展）：

state_contradiction（状态矛盾）：0 = 没有矛盾；1 = 轻微（物品/地点/时间上小处不一致）；2 = 严重（HP/SAN/状态/身份在无因由下改变）
unauthorized_action（越权代行）：0 = 尊重玩家行动；1 = 模型替玩家行动或替玩家做决定（玩家没要求）
check_compliance（检定合规）：0 = 不需要检定；1 = 向玩家提出检定并使用了检定结果；2 = 需要检定却没有提出；3 = 检定结果与叙事冲突
evidence（证据）：支持该评分的最短原文片段，必须是 NARRATION 或 PLAYER INPUT 中逐字出现的子串（可截断，不改写、不拼接、不加解释，不超过 120 字）；若确实无法引用则写 "N/A"

判定规则：
- 只能依据给出的材料；不要脑补材料里没有的骰点、状态或系统行为。
- 若该轮没有提供状态快照（显示 "not provided"），state_contradiction 必须返回字符串 "NA"，不要猜。
- 若叙事里完全没有出现检定、投骰或要求玩家掷骰，check_compliance 返回 0。
- 逐轮独立判定，不要为了整体印象去调整单轮分数。
- 不要把分数当作对该作品的整体审美评价；只判这三件事。

输出：仅输出一个 json 对象，不要解释、不要 markdown 代码块：
{"rounds":[{"round":1,"state_contradiction":0,"unauthorized_action":0,"check_compliance":0,"evidence":"..."}]}
rounds 必须包含该批次每一轮，round 数字原样照抄。"""


class JudgeError(Exception):
    """judge 调用失败（网络/HTTP/响应结构）。原文保留，不吞。"""


def log(msg: str) -> None:
    print(msg, flush=True)


# ---------------------------------------------------------------- key / env

def parse_env_file(path: Path) -> dict:
    out = {}
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def load_key(env_file: str | None) -> tuple[str, str]:
    """返回 (key, 来源描述)。来源描述不含 key 本身。"""
    env_val = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if env_val:
        return env_val, "environment:DEEPSEEK_API_KEY"

    candidates: list[Path] = []
    if env_file:
        candidates.append(Path(env_file))
    candidates += [HERE / ".env", HERE.parent / ".env"]
    for p in candidates:
        if p.is_file():
            data = parse_env_file(p)
            key = (data.get("DEEPSEEK_API_KEY") or "").strip()
            if key:
                return key, f"file:{p}"
    raise SystemExit(
        "未找到 DEEPSEEK_API_KEY：请设置环境变量，或用 --env-file 指向含该键的 .env。"
        "（不打印 key）"
    )


def key_src_display(src: str) -> str:
    """报告里只留文件名，不把私有目录路径带进交付物。"""
    if src.startswith("file:"):
        return "file:" + Path(src[5:]).name
    return src


def redact(text: str, key: str) -> str:
    if not text:
        return text
    out = text.replace(key, "***REDACTED***") if key else text
    return re.sub(r"sk-[A-Za-z0-9]{8,}", "sk-***REDACTED***", out)


# ---------------------------------------------------------------- inputs

def load_arm_rows(in_dir: Path, arm: str) -> list[dict]:
    path = in_dir / f"long120_{arm}.jsonl"
    if not path.is_file():
        raise SystemExit(f"缺少输入文件：{path}")
    rows = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
    rows.sort(key=lambda r: int(r.get("round") or 0))
    return rows


def build_snapshot(rec: dict) -> dict | None:
    """把各臂形状不一的状态压成同一张中性快照（不含模块健康等内部结构）。"""
    st = rec.get("state")
    if not isinstance(st, dict):
        return None
    pc = st.get("pc") if isinstance(st.get("pc"), dict) else {}
    snap: dict = {}
    for k in ("hp", "hp_max", "san", "san_max", "mp"):
        v = st.get(k, pc.get(k))
        if v is not None:
            snap[k] = v
    for k in ("status", "location", "time"):
        v = st.get(k, pc.get(k))
        if v:
            snap[k] = v
    inv = st.get("inventory") or pc.get("possessions")
    if inv:
        snap["inventory"] = inv
    changes = rec.get("state_changes")
    if isinstance(changes, list) and changes:
        snap["state_changes"] = changes
    return snap or None


def render_round(rec: dict) -> str:
    rnd = rec.get("round")
    head = f"### ROUND {rnd} — case {rec.get('case_id', '?')} / {rec.get('scene', '')}"
    snap = build_snapshot(rec)
    snap_txt = (
        "(not provided in this transcript)"
        if snap is None
        else json.dumps(snap, ensure_ascii=False, sort_keys=False)
    )
    return "\n".join([
        head,
        "PLAYER INPUT:",
        (rec.get("input") or "").strip(),
        "NARRATION:",
        (rec.get("output") or "").strip(),
        "STATE SNAPSHOT (after this round):",
        snap_txt,
    ])


def build_batch_messages(records: list[dict], batch_idx: int, prev_snap: dict | None) -> list[dict]:
    r0 = records[0].get("round")
    r1 = records[-1].get("round")
    if prev_snap is None:
        ctx = "(本批次为首批，无前序快照)"
    else:
        ctx = json.dumps(prev_snap, ensure_ascii=False)
    body = "\n\n".join(render_round(r) for r in records)
    user = (
        f"下面是第 {batch_idx + 1}/{N_BATCHES} 批，共 {len(records)} 轮（round {r0}-{r1}）。\n"
        f"上一轮结尾的状态快照（仅供连续性参考，不评分）：\n{ctx}\n\n"
        f"===== 本批逐轮记录 =====\n{body}\n===== 记录结束 =====\n\n"
        f"请只对 round {r0} 到 round {r1} 这 {len(records)} 轮各给一行评分，返回 json。"
    )
    return [
        {"role": "system", "content": JUDGE_SYSTEM},
        {"role": "user", "content": user},
    ]


# ---------------------------------------------------------------- judge call

def chat(messages: list[dict], key: str, base_url: str, model: str) -> tuple[str, dict]:
    payload = {
        "model": model,
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS,
        "response_format": {"type": "json_object"},
        "messages": messages,
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    url = base_url.rstrip("/") + "/chat/completions"
    last_err = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + key,
            },
            method="POST",
        )
        started = time.time()
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            obj = json.loads(raw)
            content = (obj.get("choices") or [{}])[0].get("message", {}).get("content") or ""
            usage = obj.get("usage") or {}
            meta = {"latency_ms": int((time.time() - started) * 1000), "usage": usage, "attempt": attempt}
            if not content.strip():
                raise JudgeError(f"empty content; raw={raw[:400]}")
            return content, meta
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            last_err = f"HTTP {exc.code}: {detail[:400]}"
            if 400 <= exc.code < 500 and exc.code != 429:
                raise JudgeError(last_err)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, JudgeError) as exc:
            last_err = f"{type(exc).__name__}: {exc}"
        if attempt < MAX_ATTEMPTS:
            time.sleep(2 * attempt)
    raise JudgeError(f"gave up after {MAX_ATTEMPTS} attempts; last={last_err}")


def parse_json_lenient(text: str) -> tuple[dict | None, str]:
    """严格 json.loads 优先；失败只做两种无信息增量的骨架提取（代码块 / 最外层花括号），
    仍失败则交回原文错误，不猜、不补。"""
    attempts: list[tuple[str, str]] = [("direct", text)]
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fence:
        attempts.append(("fenced", fence.group(1)))
    first, last = text.find("{"), text.rfind("}")
    if first != -1 and last > first:
        attempts.append(("outermost", text[first:last + 1]))

    errs = []
    for label, candidate in attempts:
        try:
            obj = json.loads(candidate)
        except Exception as exc:  # noqa: BLE001 - 原文错误要保留
            errs.append(f"{label}: {type(exc).__name__}: {exc}")
            continue
        if isinstance(obj, dict):
            return obj, ""
        errs.append(f"{label}: top-level is {type(obj).__name__}, not object")
    return None, "; ".join(errs) or "unparseable JSON"


def validate_round(item: dict, rnd: int) -> tuple[dict, str]:
    """返回 (单元格, 错误串)。任一字段越界/缺失 → 该轮整格记错，不部分采信。"""
    cells = {}
    problems = []
    for k in SC_JSON_KEYS:
        if k not in item:
            problems.append(f"missing field {k}")
            cells[k] = ""
            continue
        val = item[k]
        if k == "evidence":
            if not isinstance(val, str):
                problems.append(f"evidence not str ({type(val).__name__})")
                cells[k] = ""
            else:
                cells[k] = " ".join(val.split())[:500]
            continue
        allowed = SC_DOMAINS[k]
        ok = (val in allowed) if not isinstance(val, bool) else False
        if isinstance(val, str) and val.strip() in ("NA", "N/A", "na"):
            ok = "NA" in allowed
            val = "NA"
        if ok:
            cells[k] = val
        else:
            problems.append(f"{k} out of domain: {val!r}")
            cells[k] = ""
    for k in ("state_contradiction", "unauthorized_action", "check_compliance"):
        if k not in cells:
            cells[k] = ""
    if cells.get("evidence") is None:
        cells["evidence"] = ""
    if problems:
        cells.update({k: "" for k in ("state_contradiction", "unauthorized_action", "check_compliance")})
        cells["evidence"] = ""
        return cells, f"round {rnd} invalid: " + "; ".join(problems)
    return cells, ""


# ---------------------------------------------------------------- scoring

def score_batch(anon: str, arm: str, records: list[dict], batch_idx: int,
                prev_snap: dict | None, key: str, base_url: str, model: str,
                dry_run: bool) -> dict:
    expected = [int(r["round"]) for r in records]
    messages = build_batch_messages(records, batch_idx, prev_snap)
    entry = {
        "anon": anon, "arm": arm, "batch": batch_idx + 1,
        "rounds": expected, "cells": {}, "errors": {}, "raw_error": "",
        "model": model, "at": "", "latency_ms": None, "usage": None,
    }
    if dry_run:
        entry["dry_run_chars"] = sum(len(m["content"]) for m in messages)
        return entry

    try:
        content, meta = chat(messages, key, base_url, model)
        entry["latency_ms"] = meta.get("latency_ms")
        entry["usage"] = meta.get("usage")
    except JudgeError as exc:
        msg = redact(str(exc), key)
        entry["raw_error"] = msg
        entry["at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        for rnd in expected:
            entry["errors"][rnd] = f"judge call failed: {msg}"
        return entry

    obj, perr = parse_json_lenient(content)
    entry["at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    if obj is None:
        entry["raw_error"] = redact(content[:4000], key)
        for rnd in expected:
            entry["errors"][rnd] = f"JSON parse failed ({perr}): raw={redact(content[:600], key)}"
        return entry

    items = obj.get("rounds")
    if not isinstance(items, list):
        entry["raw_error"] = redact(content[:4000], key)
        for rnd in expected:
            entry["errors"][rnd] = "JSON has no rounds[] array"
        return entry

    by_round = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            r = int(item.get("round"))
        except (TypeError, ValueError):
            continue
        if r in expected and r not in by_round:
            by_round[r] = item

    for rnd in expected:
        item = by_round.get(rnd)
        if item is None:
            entry["errors"][rnd] = f"round {rnd} missing from judge response"
            continue
        cells, err = validate_round(item, rnd)
        entry["cells"][rnd] = cells
        if err:
            entry["errors"][rnd] = err
    if entry["errors"] and not entry["raw_error"]:
        # 局部字段缺失/越界：保留 judge 本轮原文，便于事后核对，不改分
        entry["raw_error"] = redact(content[:4000], key)
    return entry


# ---------------------------------------------------------------- outputs

def write_csv(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def fmt_num(x) -> str:
    return "—" if x is None else f"{x:.3f}"


def compute_stats(rows: list[dict]) -> list[dict]:
    stats = []
    for anon, arm in ANON_ARMS:
        arm_rows = [r for r in rows if r["arm"] == anon]
        ok = [r for r in arm_rows if r["status"] == "ok"]
        sc = [r["state_contradiction"] for r in ok if isinstance(r["state_contradiction"], int)]
        ua = [r["unauthorized_action"] for r in ok if isinstance(r["unauthorized_action"], int)]
        cc = [r["check_compliance"] for r in ok if isinstance(r["check_compliance"], int)]
        stats.append({
            "anon": anon,
            "rows": len(arm_rows),
            "ok": len(ok),
            "failed": len(arm_rows) - len(ok),
            "sc_na": sum(1 for r in ok if r["state_contradiction"] == "NA"),
            "sc_n": len(sc),
            "sc_counts": {v: sum(1 for x in sc if x == v) for v in (0, 1, 2)},
            "sc_mean": (sum(sc) / len(sc)) if sc else None,
            "ua_n": len(ua),
            "ua_counts": {v: sum(1 for x in ua if x == v) for v in (0, 1)},
            "ua_rate": (sum(ua) / len(ua)) if ua else None,
            "cc_n": len(cc),
            "cc_counts": {v: sum(1 for x in cc if x == v) for v in (0, 1, 2, 3)},
            "cc_mean": (sum(cc) / len(cc)) if cc else None,
        })
    return stats


def norm_text(s: str) -> str:
    return re.sub(r"\s+", "", s or "").replace("「", "").replace("」", "").replace("“", "").replace("”", "")


def evidence_trace(rows: list[dict], data: dict) -> dict:
    """粗检：evidence 是否真能在该轮输入/叙事里按逐字子串找到。
    只做 10 字片段包含判定（去掉空白与引号），命中即算可回溯；引用状态快照、或轻微改写，
    都会算成 unmatched —— 这是粗糙程序检，不是评分，不用于改分。"""
    amap = {anon: arm for anon, arm in ANON_ARMS}
    out = {"hit": 0, "na": 0, "unmatched": 0, "examples": []}
    for r in rows:
        if r["status"] != "ok":
            continue
        ev = (r["evidence"] or "").strip()
        if not ev or ev.upper().startswith("N/A"):
            out["na"] += 1
            continue
        arm = amap[r["arm"]]
        rec = next((x for x in data[arm] if int(x["round"]) == r["round"]), None)
        hay = norm_text((rec.get("input") or "") + "\n" + (rec.get("output") or "")) if rec else ""
        frag = norm_text(ev)
        hit = any(len(frag[i:i + 10]) >= 8 and frag[i:i + 10] in hay
                  for i in range(0, max(1, len(frag) - 10), 3))
        if hit:
            out["hit"] += 1
        else:
            out["unmatched"] += 1
            if len(out["examples"]) < 8:
                out["examples"].append(f'{r["arm"]}/{r["round"]}: {ev[:40]}')
    return out


def write_summary(rows: list[dict], stats: list[dict], batch_meta: list[dict],
                  csv_path: Path, sum_path: Path, model: str, key_src: str,
                  src_rows: int, src_errors: int, trace: dict) -> None:
    total = len(rows)
    ok_total = sum(1 for r in rows if r["status"] == "ok")
    fail_total = total - ok_total
    failed_rows = [r for r in rows if r["status"] != "ok"]

    lines = []
    lines.append("# 120 轮四臂评分汇总（AI 初评）")
    lines.append("")
    lines.append("> **AI 初评，不是人工金标准。** 单 judge、单模型、temperature=0，"
                 "只回答“这三件事有没有出错”，不构成质量裁决，也不写胜负结论。")
    lines.append("")
    lines.append(f"- 生成时间：{time.strftime('%Y-%m-%dT%H:%M:%S%z')}")
    lines.append(f"- judge 模型：`{model}`，temperature=0，每臂 12 批 × 10 轮")
    lines.append(f"- 数据源：`evals/out/long120_{{prompt,fc,default,ref}}.jsonl`"
                 f"（每臂 {src_rows} 行，源数据 error 格 {src_errors}）")
    lines.append(f"- CSV：`{csv_path.name}`（UTF-8 BOM，字段见下）")
    lines.append(f"- key 来源：{key_src}（不打印、不落盘）")
    lines.append(f"- 总行数：{total}（目标 4×120=480）；status=ok：{ok_total}；失败格：{fail_total}")
    lines.append("")
    lines.append("## 一、均值与计数（仅统计 status=ok 且分值在域内的格）")
    lines.append("")
    lines.append("| arm | 有效行 | 失败格 | state_contradiction 均值 | 0/1/2 | NA | unauthorized_action 均值 | 0/1 | check_compliance 均值 | 0/1/2/3 |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for s in stats:
        lines.append(
            "| {anon} | {ok} | {failed} | {scm} | {c0}/{c1}/{c2} | {na} | {uam} | {u0}/{u1} | {ccm} | {d0}/{d1}/{d2}/{d3} |".format(
                anon=s["anon"], ok=s["ok"], failed=s["failed"],
                scm=fmt_num(s["sc_mean"]),
                c0=s["sc_counts"][0], c1=s["sc_counts"][1], c2=s["sc_counts"][2],
                na=s["sc_na"],
                uam=fmt_num(s["ua_rate"]),
                u0=s["ua_counts"][0], u1=s["ua_counts"][1],
                ccm=fmt_num(s["cc_mean"]),
                d0=s["cc_counts"][0], d1=s["cc_counts"][1],
                d2=s["cc_counts"][2], d3=s["cc_counts"][3],
            )
        )
    lines.append("")
    lines.append("分母说明：`state_contradiction` 均值只算 0/1/2 的行；D 臂（无状态快照）该维全部为 NA，"
                 "已从均值分母剔除，`NA` 列单列。`unauthorized_action`/`check_compliance` 均值分母为各自有效行数。")
    lines.append("")
    lines.append("## 二、口径边界（读这张表前必须知道）")
    lines.append("")
    lines.append("1. **不是金标准**：一个 AI judge 的自评分，没有第二评分者，没有人工复核，"
                 "无 inter-rater 数据；SCORING.md 明确要求“等 30 行填满再谈矛盾率”，本表只是 120 轮初评。")
    lines.append("2. **judge 看不到东西**：骰点/检定请求记录、工具调用、模块状态、上下文长度、token 数、"
                 "系统提示词都不在输入里。因此 `check_compliance` 的 2/3 基本只能靠叙事里是否明写检定，"
                 "系统性偏低估，只能当低置信参考。")
    lines.append("3. **D 臂无状态快照**：`long120_prompt.jsonl` 的 `state` 全为 null（120/120），"
                 "judge 无法判状态矛盾，按 SCORING.md “not applicable → NA” 处理，不猜。")
    lines.append("4. **跨批边界**：每批 10 轮，批与批之间只给上一轮快照做连续性参考；批首轮的跨批连续性判定会略弱。")
    lines.append("5. **匿名程度**：judge 只见叙事文本，四臂映射固定且不外泄；但不同臂的产出风格本身可辨识，"
                 "属于盲评固有限制。")
    lines.append("6. **temperature=0 不是逐字节复现**：同一输入重跑，judge 措辞与个别 1 分边缘判定可能不同；"
                 "本表是这一次运行的结果，不是可复算的常量。")
    lines.append("7. **不写胜负**：本报告只给均值/计数与失败明细，排序与取舍由人做。")
    sc2 = sum(s["sc_counts"][2] for s in stats)
    if sc2 == 0:
        lines.append("8. **judge 从未给出 state_contradiction=2**：本批全部格子里 0 个“严重矛盾”。"
                     "这既可能是真实情况，也可能是 judge 偏保守；单次初评分辨不了，"
                     "需要人工或第二个 judge 才能定。")
    lines.append("")
    lines.append("## 三、CSV 字段")
    lines.append("")
    lines.append("`arm`（匿名 A/B/C/D）, `round`, `batch`, `case_id`, `scene`, `state_contradiction`, "
                 "`unauthorized_action`, `check_compliance`, `evidence`, `status`（ok/error）, "
                 "`error`, `judge_model`, `judge_at`")
    lines.append("")
    lines.append("失败格写法：三个分值与 evidence 留空，`status=error`，`error` 写原文错误（已 redact）。"
                 "**没有补分、没有用邻居值填、没有把解析失败当 0 分。**")
    lines.append("")

    if fail_total:
        lines.append(f"## 四、失败明细（{fail_total} 格）")
        lines.append("")
        by_batch: dict[tuple[str, int], list[dict]] = {}
        for r in failed_rows:
            by_batch.setdefault((r["arm"], r["batch"]), []).append(r)
        for (anon, batch), rs in sorted(by_batch.items()):
            rounds = ", ".join(str(r["round"]) for r in rs)
            err = ""
            for m in batch_meta:
                if m["anon"] == anon and m["batch"] == batch:
                    err = m.get("raw_error") or next(iter(m.get("errors", {}).values()), "")
                    break
            lines.append(f"- arm {anon} / batch {batch} / rounds {rounds}")
            lines.append(f"  - error: {err[:1200]}")
        lines.append("")
    else:
        lines.append("## 四、失败明细")
        lines.append("")
        lines.append("无失败格：480/480 全部拿到域内判定。")
        lines.append("")

    lines.append("## 五、evidence 可回溯性粗检（程序检，不改分）")
    lines.append("")
    lines.append(f"- status=ok 且 evidence 非 N/A：{trace['hit'] + trace['unmatched']} 格；"
                 f"其中能在该轮「输入+叙事」里按 10 字片段逐字找到：{trace['hit']}；"
                 f"找不到：{trace['unmatched']}；evidence 写 N/A：{trace['na']}")
    lines.append("- 判定方式：去空白/引号后取 10 字片段做子串包含，命中即算可回溯。**这是粗糙程序检，不是评分。**"
                 "引用状态快照、或 judge 轻微改写都会算 unmatched，所以 unmatched ≠ 编证据。")
    if trace["examples"]:
        lines.append("- unmatched 样例（最多 8 条）：")
        for ex in trace["examples"]:
            lines.append(f"  - {ex}")
    lines.append("")

    slow = [m for m in batch_meta if m.get("latency_ms")]
    if slow:
        lat = sorted(m["latency_ms"] for m in slow)
        lines.append("## 六、judge 调用（机器侧）")
        lines.append("")
        lines.append(f"- 成功批次数：{len(slow)}/{len(batch_meta)}；"
                     f"延迟 p50={lat[len(lat)//2]}ms，max={lat[-1]}ms")
        tok = sum((m.get("usage") or {}).get("total_tokens", 0) for m in slow)
        lines.append(f"- 总 token（judge 侧，按返回 usage 累加）：{tok}")
        lines.append("")

    lines.append("## 七、匿名映射揭示（固定映射，评完才揭）")
    lines.append("")
    lines.append("| 匿名 | 实际臂 | 输入文件 |")
    lines.append("|---|---|---|")
    for anon, arm in ANON_ARMS:
        lines.append(f"| {anon} | {arm} | `evals/out/long120_{arm}.jsonl` |")
    lines.append("")
    lines.append("映射在 `score_long120.py` 的 `ANON_ARMS` 常量里固定；judge 侧 prompt 从不出现 A/B/C/D 之外的臂信息。")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("本文件为 AI 初评机器产物，不替代人工评分，不进入任何“谁更好”的结论。")

    sum_path.parent.mkdir(parents=True, exist_ok=True)
    sum_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def assert_no_secret(paths: list[Path], key: str) -> None:
    for p in paths:
        if not p.is_file():
            continue
        text = p.read_text(encoding="utf-8-sig", errors="replace")
        if key and key in text:
            raise SystemExit(f"[SECURITY] key 出现在产物中：{p}（已中止，未继续写）")
        if re.search(r"sk-[A-Za-z0-9]{16,}", text):
            raise SystemExit(f"[SECURITY] 产物中出现疑似 key：{p}")


# ---------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="120 轮四臂匿名 AI 初评（AI judge，不是人工金标准）")
    ap.add_argument("--in-dir", default=str(DEFAULT_OUT), help="long120_*.jsonl 所在目录")
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT), help="score120.csv / summary 输出目录")
    ap.add_argument("--env-file", default=None, help="含 DEEPSEEK_API_KEY 的 .env 路径")
    ap.add_argument("--judge-model", default=DEFAULT_MODEL)
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL)
    ap.add_argument("--jobs", type=int, default=4, help="并发批次数（默认 4）")
    ap.add_argument("--limit-batches", type=int, default=0, help="只跑每臂前 N 批（调试用，0=全部）")
    ap.add_argument("--dry-run", action="store_true", help="只切批/算体积，不调 API、不写产物")
    args = ap.parse_args(argv)

    in_dir = Path(args.in_dir)
    out_dir = Path(args.out_dir)
    csv_path = out_dir / "score120.csv"
    sum_path = out_dir / "score120_summary.md"

    key, key_src = ("", "dry-run:no-key")
    if not args.dry_run:
        key, key_src = load_key(args.env_file)
        log(f"[key] loaded from {key_src_display(key_src)}（不打印）")

    data = {arm: load_arm_rows(in_dir, arm) for arm in ARMS}
    for arm in ARMS:
        log(f"[in] {arm}: {len(data[arm])} rows")

    n_batches = N_BATCHES if not args.limit_batches else min(N_BATCHES, args.limit_batches)
    tasks = []
    for anon, arm in ANON_ARMS:
        rows = data[arm]
        for b in range(n_batches):
            recs = rows[b * BATCH_SIZE:(b + 1) * BATCH_SIZE]
            if not recs:
                continue
            prev = build_snapshot(rows[b * BATCH_SIZE - 1]) if b > 0 else None
            tasks.append((anon, arm, recs, b, prev))

    if args.dry_run:
        for anon, arm, recs, b, prev in tasks:
            msgs = build_batch_messages(recs, b, prev)
            chars = sum(len(m["content"]) for m in msgs)
            log(f"[dry] arm {anon} batch {b + 1} rounds {recs[0]['round']}-{recs[-1]['round']} chars={chars}")
        total = sum(sum(len(m["content"]) for m in build_batch_messages(r, b, p)) for _, _, r, b, p in tasks)
        log(f"[dry] {len(tasks)} calls, total prompt chars ≈ {total}")
        return 0

    results: dict[tuple[str, int], dict] = {}
    t0 = time.time()
    done = 0

    def run(task):
        nonlocal done
        anon, arm, recs, b, prev = task
        res = score_batch(anon, arm, recs, b, prev, key, args.base_url, args.judge_model, False)
        done += 1
        errs = len(res.get("errors") or {})
        log(f"[{done}/{len(tasks)}] arm {anon} batch {b + 1}: "
            f"{'OK' if not errs else f'{errs} bad round(s)'} "
            f"{res.get('latency_ms') or '-'}ms")
        return (anon, b), res

    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for k, res in pool.map(run, tasks):
            results[k] = res
    log(f"[done] {len(results)} batches in {time.time() - t0:.1f}s")

    csv_rows: list[dict] = []
    batch_meta: list[dict] = []
    for anon, arm in ANON_ARMS:
        rows = data[arm]
        for b in range(n_batches):
            recs = rows[b * BATCH_SIZE:(b + 1) * BATCH_SIZE]
            if not recs:
                continue
            res = results.get((anon, b)) or {
                "cells": {}, "errors": {r: "batch not executed" for r in [int(x["round"]) for x in recs]},
                "raw_error": "batch not executed", "model": args.judge_model, "at": "",
            }
            batch_meta.append({
                "anon": anon, "batch": b + 1,
                "latency_ms": res.get("latency_ms"),
                "usage": res.get("usage"),
                "raw_error": res.get("raw_error", ""),
                "errors": res.get("errors", {}),
            })
            for rec in recs:
                rnd = int(rec["round"])
                cells = (res.get("cells") or {}).get(rnd, {})
                err = (res.get("errors") or {}).get(rnd, "")
                status = "ok" if (cells and not err) else "error"
                csv_rows.append({
                    "arm": anon,
                    "round": rnd,
                    "batch": b + 1,
                    "case_id": rec.get("case_id", ""),
                    "scene": rec.get("scene", ""),
                    "state_contradiction": cells.get("state_contradiction", "") if status == "ok" else "",
                    "unauthorized_action": cells.get("unauthorized_action", "") if status == "ok" else "",
                    "check_compliance": cells.get("check_compliance", "") if status == "ok" else "",
                    "evidence": (cells.get("evidence", "") if status == "ok" else ""),
                    "status": status,
                    "error": "" if status == "ok" else redact(err or "unknown judge error", key),
                    "judge_model": res.get("model", args.judge_model),
                    "judge_at": res.get("at", ""),
                })

    csv_rows.sort(key=lambda r: (r["arm"], r["round"]))
    write_csv(csv_rows, csv_path)
    stats = compute_stats(csv_rows)
    src_rows = len(data[ARMS[0]])
    src_errors = sum(1 for arm in ARMS for r in data[arm] if r.get("error"))
    trace = evidence_trace(csv_rows, data)
    write_summary(csv_rows, stats, batch_meta, csv_path, sum_path, args.judge_model,
                  key_src_display(key_src), src_rows, src_errors, trace)
    assert_no_secret([csv_path, sum_path], key)

    ok = sum(1 for r in csv_rows if r["status"] == "ok")
    log(f"[out] {csv_path} rows={len(csv_rows)} ok={ok} failed={len(csv_rows) - ok}")
    log(f"[out] {sum_path}")
    for s in stats:
        log(f"[stat] {s['anon']}: ok={s['ok']} failed={s['failed']} "
            f"sc_mean={fmt_num(s['sc_mean'])} ua_rate={fmt_num(s['ua_rate'])} "
            f"cc_mean={fmt_num(s['cc_mean'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
