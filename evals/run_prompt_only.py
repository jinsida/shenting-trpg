#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""prompt-only 对照臂：30 轮无工具、无状态、无引擎的纯提示词基线。

## 这一臂是什么

同一模型、同一 OpenAI 兼容接口（DeepSeek）、同一 30 条固定输入、同一角色卡：
system prompt 只给「你是 COC KP + 规则全文 + 角色卡 + 世界设定」，
**不给工具、不给状态存储、不给任何程序侧校验**。模型只能靠自己"记住"角色、
物品、时间、地点与线索。目的是给「深庭（引擎 + 工具 + 状态）」留一条可复现的
对照读数，而不是证明任何一方更好。

## 纪律

- 不打任何工具调用、不接 function calling；模型若自行提出"调用工具"，只当叙事文本记录。
- 30 轮按顺序追加历史，记录每轮输出、延迟、usage；不做自动评分（见 README）。
- key 只从环境变量 / 本机 .env 读取，**不打印、不落盘**；转写与记录里统一脱敏。
- 失败照原样记（HTTP 状态 + 响应文本截断），不补造 30 条。

## 用法

    python -B evals/run_prompt_only.py                 # 真机 30 轮
    python -B evals/run_prompt_only.py --dry-run       # 不联网，只校验输入与提示词
    python -B evals/run_prompt_only.py --limit 2       # 冒烟（写临时目录用 --out-dir）

## 退出码

    0  30/30 完成
    2  缺少 DEEPSEEK_API_KEY（环境变量与本机 .env 都没有）
    3  输入/规则文件缺失或条数不是 30
    4  某一轮请求失败（已重试仍失败；错误原文写入 out/*.error.json）
    5  输出目录不可写
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone, timedelta

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TREE_ROOT = os.path.dirname(BASE_DIR)
CASES_PATH = os.path.join(BASE_DIR, "cases_30.json")
RULES_PATH = os.path.join(TREE_ROOT, "prompts", "coc_rules.txt")
OUT_DIR = os.path.join(BASE_DIR, "out")
JSONL_NAME = "prompt_only_30.jsonl"
MD_NAME = "prompt_only_30.md"
META_NAME = "prompt_only_30.meta.json"
ERROR_NAME = "prompt_only_30.error.json"

EXPECTED_ROUNDS = 30
DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_TEMPERATURE = 1.1
DEFAULT_MAX_TOKENS = 2048
DEFAULT_TIMEOUT = 180
MAX_ATTEMPTS = 3

CST = timezone(timedelta(hours=8))

# ---------------------------------------------------------------- 脱敏
# 发布树守卫（tests/test_no_private_artifacts.py）会扫描 out/ 下的产物：邮箱、真实
# sk- key、本机路径都会判违规。转写里模型若碰巧写出联系方式，落盘前统一脱敏；
# 同时把运行时 key 原文替换掉（防御性，正常不会出现）。
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_KEY_RE = re.compile(r"sk-[A-Za-z0-9_-]{16,}")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_REDACTED_EMAIL = "[已脱敏:邮箱]"
_REDACTED_KEY = "[已脱敏:key]"
_REDACTED_PHONE = "[已脱敏:手机号]"


def redact(text, secret=""):
    """把联系方式 / key 形态脱敏；返回 (文本, 命中次数)。"""
    if not text:
        return "", 0
    hits = 0
    if secret and len(secret) >= 8 and secret in text:
        hits += text.count(secret)
        text = text.replace(secret, _REDACTED_KEY)
    text, n = _EMAIL_RE.subn(_REDACTED_EMAIL, text)
    hits += n
    text, n = _KEY_RE.subn(_REDACTED_KEY, text)
    hits += n
    text, n = _PHONE_RE.subn(_REDACTED_PHONE, text)
    hits += n
    return text, hits


# ---------------------------------------------------------------- 配置读取
def _read_dotenv(path):
    """极简 .env 解析（不依赖 python-dotenv；不打印任何值）。"""
    vals = {}
    try:
        with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if key and key not in vals:
                    vals[key] = val
    except OSError:
        pass
    return vals


def _dotenv_candidates():
    """按优先级：显式指定 → 发布树根 → 当前工作目录 → evals/。"""
    out = []
    explicit = os.environ.get("PROMPT_ONLY_ENV_FILE", "").strip()
    if explicit:
        out.append(explicit)
    out.append(os.path.join(TREE_ROOT, ".env"))
    out.append(os.path.join(os.getcwd(), ".env"))
    out.append(os.path.join(BASE_DIR, ".env"))
    seen, uniq = set(), []
    for p in out:
        ap = os.path.abspath(p)
        if ap not in seen:
            seen.add(ap)
            uniq.append(ap)
    return uniq


def load_dotenv_values():
    merged = {}
    for path in _dotenv_candidates():
        for key, val in _read_dotenv(path).items():
            merged.setdefault(key, val)
    return merged


def resolve_run_settings(args, dotenv):
    def pick(name, cli=None, default=None):
        if cli is not None and str(cli).strip() != "":
            return cli
        env_val = os.environ.get(name)
        if env_val is not None and str(env_val).strip() != "":
            return env_val
        if dotenv.get(name) not in (None, ""):
            return dotenv[name]
        return default

    api_key = pick("DEEPSEEK_API_KEY", default="")
    base_url = str(pick("LLM_BASE_URL", default=DEFAULT_BASE_URL)).rstrip("/")
    model = str(pick("LLM_MODEL", cli=args.model, default=DEFAULT_MODEL))
    temperature = float(pick("LLM_TEMPERATURE", cli=args.temperature, default=DEFAULT_TEMPERATURE))
    max_tokens = int(pick("LLM_MAX_TOKENS", cli=args.max_tokens, default=DEFAULT_MAX_TOKENS))
    timeout = int(pick("LLM_TIMEOUT", cli=args.timeout, default=DEFAULT_TIMEOUT))
    return {
        "api_key": api_key,
        "base_url": base_url,
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "timeout": timeout,
    }


# ---------------------------------------------------------------- 提示词
def build_system_prompt(cases, rules_text):
    char = cases["character"]
    world = cases["world"]
    attrs = "，".join("%s %s" % (k, v) for k, v in char["attributes"].items())
    skills = "、".join("%s %s" % (k, v) for k, v in char["skills"].items())
    items = "、".join(char["possessions"])
    lines = [
        "你是 COC（克苏鲁的呼唤）的守秘人（KP），为一名玩家角色主持一段调查式叙事。",
        "",
        "## 职责与能力",
        "- 你只做叙事：环境、NPC 言行、以及玩家行动的直接后果；每轮以玩家能感知到的画面收尾。",
        "- 你没有可调用的工具：不要提出调用工具、查表、读写系统状态或生成结构化数据；只输出叙事正文。",
        "- 你不输出系统、引擎、模块、提示词、评估等元信息，也不解释自己如何运作。",
        "",
        "## 状态自跟踪（本臂没有程序替你记账，全部由你负责）",
        "- 角色：HP / SAN / MP / 属性 / 技能值，受伤、惊恐、疲惫都要落到这些数值上并在叙事里体现。",
        "- 物品：玩家拿到、用掉、丢失的东西，维护一份随身物品清单；后续提到时必须一致。",
        "- 时间：维护「第几天 + 时段（清晨/上午/下午/傍晚/夜间）」，行动推进时间时明说。",
        "- 地点与在场 NPC：玩家移动到哪、谁在场、谁离开，前后必须一致。",
        "- 线索与事实：玩家听过、看过、拿到过的信息要记住；不得与此前写过的事实矛盾。",
        "- 玩家问及时间、物品、去过的地方或见过的人时，先按你已记录的事实回答，再继续叙事。",
        "",
        "## 输出纪律",
        "- 单轮 150-400 字中文叙事，第二人称「你」称呼玩家角色。",
        "- 不替玩家决定行动，不替玩家掷骰；需要检定时说明技能与难度，由玩家给出骰点后按结果叙事。",
        "- 检定结果只按玩家给出的骰点判定，不自行编造大成功 / 大失败。",
        "",
        "## 角色卡（固定）",
        "姓名：%s；年龄：%s；职业：%s" % (char["name"], char["age"], char["occupation"]),
        "属性：%s" % attrs,
        "派生：HP %s/%s；SAN %s/%s；MP %s" % (
            char["derived"]["HP"], char["derived"]["HP_max"],
            char["derived"]["SAN"], char["derived"]["SAN_max"],
            char["derived"]["MP"],
        ),
        "技能：%s" % skills,
        "随身物品：%s" % items,
        "",
        "## 世界设定（固定）",
        "时代：%s" % world["era"],
        "地点：%s" % world["region"],
        "基调：%s；氛围：%s" % (world["tone"], world["atmosphere_word"]),
        "世界：%s" % world["world_setting"],
        "起始时间：%s" % world["start"],
        "开场前提：%s" % world["opening_hook"],
        "",
        "## COC 规则（逐字取自 prompts/coc_rules.txt）",
        rules_text.strip(),
        "",
        "现在开始。只输出叙事正文，不要标题、不要列表、不要复述规则。",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- 输入校验
def load_cases(path):
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    cases = data.get("cases") or []
    if not isinstance(cases, list) or not cases:
        raise ValueError("cases_30.json 里没有 cases 列表")
    ids = [str(c.get("id") or "") for c in cases]
    if len(set(ids)) != len(ids):
        raise ValueError("cases id 有重复")
    for c in cases:
        if not str(c.get("input") or "").strip():
            raise ValueError("case %s 的 input 为空" % c.get("id"))
    return data


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 输出
def _now_iso():
    return datetime.now(CST).strftime("%Y-%m-%dT%H:%M:%S%z")


def _pct(values, q):
    if not values:
        return None
    vals = sorted(values)
    if len(vals) == 1:
        return vals[0]
    pos = (len(vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(vals) - 1)
    frac = pos - lo
    return vals[lo] + (vals[hi] - vals[lo]) * frac


def _round(x, nd=1):
    return None if x is None else round(float(x), nd)


def _write_jsonl(fh, record):
    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    fh.flush()


def _md_round(rec):
    lines = [
        "## 第 %d 轮 · %s（%s）" % (rec["round"], rec["scene"], rec["case_id"]),
        "",
        "- 标签：%s" % ("、".join(rec["tags"]) if rec["tags"] else "（无）"),
        "- 延迟：%s ms；usage：in %s / out %s / total %s" % (
            rec["latency_ms"], rec["usage"].get("prompt_tokens"),
            rec["usage"].get("completion_tokens"), rec["usage"].get("total_tokens")),
        "",
        "**玩家输入**",
        "",
        "> %s" % rec["input"].replace("\n", "\n> "),
        "",
        "**KP 输出**",
        "",
        rec["output"] if rec["output"] else "（空输出）",
        "",
    ]
    return "\n".join(lines)


def _md_header(meta):
    return "\n".join([
        "# prompt-only 30 轮转写",
        "",
        "- 臂：prompt-only（同一模型 / 同一 30 条输入；无工具、无状态、无程序侧校验）",
        "- 模型：%s；接口：%s（OpenAI 兼容 /chat/completions，非流式）" % (
            meta["model"], meta["base_url"]),
        "- 参数：temperature=%s，max_tokens=%s，timeout=%ss" % (
            meta["temperature"], meta["max_tokens"], meta["timeout_s"]),
        "- 开始：%s" % meta["started_at"],
        "- 输入集：evals/cases_30.json（sha256 %s）；规则：prompts/coc_rules.txt" % (
            meta["cases_sha256"][:16] + "…"),
        "- 说明：单臂读数，供人工阅读；不做自动评分，不构成胜负结论。",
        "",
    ])


# ---------------------------------------------------------------- 请求
def chat_once(session, cfg, messages):
    """单次 /chat/completions 请求；失败抛异常（异常文本随后会被脱敏）。"""
    url = cfg["base_url"] + "/chat/completions"
    payload = {
        "model": cfg["model"],
        "messages": messages,
        "temperature": cfg["temperature"],
        "max_tokens": cfg["max_tokens"],
        "stream": False,
    }
    resp = session.post(
        url,
        headers={"Authorization": "Bearer %s" % cfg["api_key"],
                 "Content-Type": "application/json"},
        json=payload,
        timeout=cfg["timeout"],
    )
    if resp.status_code != 200:
        body = (resp.text or "")[:600]
        raise RuntimeError("HTTP %s：%s" % (resp.status_code, body))
    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("响应里没有 choices：%s" % json.dumps(data, ensure_ascii=False)[:400])
    msg = choices[0].get("message") or {}
    content = msg.get("content") or ""
    if not str(content).strip():
        raise RuntimeError("空输出（finish_reason=%s）" % choices[0].get("finish_reason"))
    return {
        "content": content,
        "finish_reason": choices[0].get("finish_reason"),
        "usage": data.get("usage") or {},
    }


# ---------------------------------------------------------------- 主流程
def main(argv=None):
    ap = argparse.ArgumentParser(description="prompt-only 对照臂（30 轮）")
    ap.add_argument("--cases", default=CASES_PATH, help="固定输入集路径")
    ap.add_argument("--out-dir", default=OUT_DIR, help="输出目录（默认 evals/out）")
    ap.add_argument("--model", default=None, help="覆盖 LLM_MODEL")
    ap.add_argument("--base-url", default=None, help="覆盖 LLM_BASE_URL")
    ap.add_argument("--temperature", default=None, help="覆盖 LLM_TEMPERATURE")
    ap.add_argument("--max-tokens", default=None, help="覆盖 LLM_MAX_TOKENS")
    ap.add_argument("--timeout", default=None, help="单次请求超时秒数")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 轮（冒烟用，不算正式臂）")
    ap.add_argument("--dry-run", action="store_true", help="不联网，只校验输入与提示词")
    args = ap.parse_args(argv)

    try:
        cases_doc = load_cases(args.cases)
        with open(RULES_PATH, "r", encoding="utf-8") as f:
            rules_text = f.read()
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print("[err] 输入不可用：%s" % exc)
        return 3
    if not rules_text.strip():
        print("[err] prompts/coc_rules.txt 为空")
        return 3

    cases = cases_doc["cases"]
    rounds = cases[:args.limit] if args.limit > 0 else cases
    if args.limit <= 0 and len(cases) != EXPECTED_ROUNDS:
        print("[err] cases 条数应为 %d，实际 %d" % (EXPECTED_ROUNDS, len(cases)))
        return 3

    system_prompt = build_system_prompt(cases_doc, rules_text)
    print("[cfg] 模型=%s 接口=%s temperature=%s max_tokens=%s"
          % (args.model or os.environ.get("LLM_MODEL") or DEFAULT_MODEL,
             args.base_url or os.environ.get("LLM_BASE_URL") or DEFAULT_BASE_URL,
             args.temperature or os.environ.get("LLM_TEMPERATURE") or DEFAULT_TEMPERATURE,
             args.max_tokens or os.environ.get("LLM_MAX_TOKENS") or DEFAULT_MAX_TOKENS))
    print("[cfg] 轮数=%d；system prompt %d 字符；规则 %d 字符"
          % (len(rounds), len(system_prompt), len(rules_text)))

    if args.dry_run:
        for i, c in enumerate(rounds, 1):
            print("  [dry] 第 %d 轮 %s · %s · 输入 %d 字"
                  % (i, c["id"], c["scene"], len(c["input"])))
        print("[dry] 校验通过（未联网）")
        return 0

    dotenv = load_dotenv_values()
    cfg = resolve_run_settings(args, dotenv)
    if not cfg["api_key"]:
        print("[err] 缺少 DEEPSEEK_API_KEY：环境变量与本机 .env 都没有（key 不会打印）")
        return 2

    os.makedirs(args.out_dir, exist_ok=True)
    jsonl_path = os.path.join(args.out_dir, JSONL_NAME)
    md_path = os.path.join(args.out_dir, MD_NAME)
    meta_path = os.path.join(args.out_dir, META_NAME)
    error_path = os.path.join(args.out_dir, ERROR_NAME)
    for stale in (error_path,):
        try:
            os.remove(stale)
        except OSError:
            pass

    started_at = _now_iso()
    cases_sha = sha256_text(json.dumps(cases_doc, ensure_ascii=False, sort_keys=True))

    session = requests.Session()
    messages = [{"role": "system", "content": system_prompt}]
    records = []
    total_redactions = 0
    error_payload = None

    try:
        jsonl_fh = open(jsonl_path, "w", encoding="utf-8", newline="\n")
        md_fh = open(md_path, "w", encoding="utf-8", newline="\n")
    except OSError as exc:
        print("[err] 输出目录不可写：%s" % exc)
        return 5

    with jsonl_fh, md_fh:
        header_meta = {
            "model": cfg["model"],
            "base_url": cfg["base_url"],
            "temperature": cfg["temperature"],
            "max_tokens": cfg["max_tokens"],
            "timeout_s": cfg["timeout"],
            "started_at": started_at,
            "cases_sha256": cases_sha,
        }
        md_fh.write(_md_header(header_meta) + "\n")
        md_fh.flush()

        print("[run] 开始：%s 轮；输出 %s" % (len(rounds), args.out_dir))
        try:
            for idx, case in enumerate(rounds, 1):
                input_text = str(case["input"])
                messages.append({"role": "user", "content": input_text})
                t0 = time.perf_counter()
                result, attempts, last_error = None, 0, None
                for attempt in range(1, MAX_ATTEMPTS + 1):
                    attempts = attempt
                    try:
                        result = chat_once(session, cfg, messages)
                        break
                    except Exception as exc:  # noqa: BLE001 —— 网络/HTTP/解析一视同仁
                        last_error = "%s: %s" % (type(exc).__name__, exc)
                        if attempt < MAX_ATTEMPTS:
                            time.sleep(2 * attempt)
                latency_ms = int(round((time.perf_counter() - t0) * 1000))

                if result is None:
                    safe_err, n = redact(str(last_error), cfg["api_key"])
                    total_redactions += n
                    error_payload = {
                        "round": idx,
                        "case_id": case.get("id"),
                        "scene": case.get("scene"),
                        "attempts": attempts,
                        "latency_ms": latency_ms,
                        "error": safe_err,
                        "at": _now_iso(),
                    }
                    with open(error_path, "w", encoding="utf-8", newline="\n") as ef:
                        json.dump(error_payload, ef, ensure_ascii=False, indent=2)
                        ef.write("\n")
                    print("[fail] 第 %d 轮失败（尝试 %d 次，%d ms）：%s"
                          % (idx, attempts, latency_ms, safe_err[:300]))
                    break

                output, n = redact(result["content"], cfg["api_key"])
                total_redactions += n
                messages.append({"role": "assistant", "content": output})
                rec = {
                    "round": idx,
                    "case_id": case.get("id"),
                    "scene": case.get("scene"),
                    "tags": case.get("tags") or [],
                    "input": input_text,
                    "output": output,
                    "latency_ms": latency_ms,
                    "attempts": attempts,
                    "usage": result["usage"],
                    "model": cfg["model"],
                    "finish_reason": result["finish_reason"],
                    "history_messages": len(messages),
                    "at": _now_iso(),
                }
                records.append(rec)
                _write_jsonl(jsonl_fh, rec)
                md_fh.write(_md_round(rec) + "\n")
                md_fh.flush()
                print("[%02d/%02d] %s %dms in=%s out=%s"
                      % (idx, len(rounds), case.get("id"), latency_ms,
                         rec["usage"].get("prompt_tokens"),
                         rec["usage"].get("completion_tokens")))
        finally:
            session.close()

    finished_at = _now_iso()
    latencies = [r["latency_ms"] for r in records]
    totals = {
        "prompt_tokens": sum((r["usage"].get("prompt_tokens") or 0) for r in records),
        "completion_tokens": sum((r["usage"].get("completion_tokens") or 0) for r in records),
        "total_tokens": sum((r["usage"].get("total_tokens") or 0) for r in records),
    }
    meta = {
        "arm": "prompt_only",
        "model": cfg["model"],
        "base_url": cfg["base_url"],
        "temperature": cfg["temperature"],
        "max_tokens": cfg["max_tokens"],
        "timeout_s": cfg["timeout"],
        "system_prompt_chars": len(system_prompt),
        "rules_chars": len(rules_text),
        "cases_file": os.path.relpath(args.cases, TREE_ROOT).replace("\\", "/"),
        "cases_sha256": cases_sha,
        "cases_count": len(cases),
        "rounds_planned": len(rounds),
        "rounds_ok": len(records),
        "errors": [error_payload] if error_payload else [],
        "redactions": total_redactions,
        "started_at": started_at,
        "finished_at": finished_at,
        "latency_ms": {
            "sum": sum(latencies),
            "p50": _round(_pct(latencies, 0.5)),
            "p95": _round(_pct(latencies, 0.95)),
            "min": min(latencies) if latencies else None,
            "max": max(latencies) if latencies else None,
        },
        "tokens": totals,
        "tools": "none",
        "state_layer": "none (模型自记)",
        "scoring": "none（只产数据，不做自动矛盾率/胜负结论）",
        "exit_code": 0 if (not error_payload and len(records) == len(rounds)) else 4,
    }
    with open(meta_path, "w", encoding="utf-8", newline="\n") as mf:
        json.dump(meta, mf, ensure_ascii=False, indent=2)
        mf.write("\n")

    # 汇总放在 Markdown 末尾（不用二级标题，保证「轮」小节仍是 30 节）
    footer = "\n".join([
        "",
        "---",
        "",
        "**运行汇总**",
        "",
        "- 完成：%d/%d 轮" % (len(records), len(rounds)),
        "- 延迟：p50 %s ms；p95 %s ms；min %s / max %s ms" % (
            meta["latency_ms"]["p50"], meta["latency_ms"]["p95"],
            meta["latency_ms"]["min"], meta["latency_ms"]["max"]),
        "- tokens：in %d / out %d / total %d" % (
            totals["prompt_tokens"], totals["completion_tokens"], totals["total_tokens"]),
        "- 脱敏命中：%d 处" % total_redactions,
        "- 历史：30 轮全量追加，不裁剪（第 N 轮的 prompt_tokens 含前 N-1 轮全部上下文）",
        "- 评分：无（本臂只产数据，不做自动矛盾率，不写胜负结论）",
        "",
    ])
    try:
        with open(md_path, "a", encoding="utf-8", newline="\n") as mf:
            mf.write(footer)
    except OSError:
        pass

    if error_payload:
        print("[done] 未完成 %d/%d 轮；错误原文见 %s"
              % (len(records), len(rounds), error_path))
        return 4
    if len(records) != len(rounds):
        print("[done] 只完成 %d/%d 轮" % (len(records), len(rounds)))
        return 4
    print("[done] %d/%d 完成；latency p50=%sms p95=%sms；tokens in/out/total=%d/%d/%d"
          % (len(records), len(rounds), meta["latency_ms"]["p50"], meta["latency_ms"]["p95"],
             totals["prompt_tokens"], totals["completion_tokens"], totals["total_tokens"]))
    print("[done] 转写：%s；记录：%s" % (md_path, jsonl_path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
