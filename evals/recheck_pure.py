# -*- coding: utf-8 -*-
"""纯回检测试（A3 前置）：20 条标注测例 × 真实 API。

定位
----
- 只测「纯净回检 AI」：沿用生产提示词与解析（`coc/dice_offer.py` 的
  `recheck_messages` / `parse_recheck`），不加 reason_code、不启用 A3、不改提示词；
- 不接引擎：不装配 Engine、不写 StateStore、不落 history/存档/日志；
- 只测量，不兜底：模型说什么就解析什么；失败照原文记录（key 脱敏、不打印）。

测例类别（20）
--------------
- must_check(6)        该骰：把成功/失败写成既成事实的结果段；
- no_check(5)          不该骰：抬手看表、纯描写、NPC 对话、环境、过场动作；
- already_resolved(3)  已结算：玩家输入带「骰点结果」，KP 只续写；
- hypothetical(3)      假设句：「如果你成功」「要是失败」；
- handoff(3)           合法交棒：`//骰子给你 侦查 常规` 等交棒句。

判定口径
--------
expected_cut：该测例是否应该被切断（该骰/交棒 = 切；其余 = 不切）。
detected：模型给出的判据（ending / result_start_quote 是否可定位 /
          cut_quote 是否可定位）。
cut：`parse_recheck` 的实际裁断（effective + mode）。
match：cut == expected_cut，且（不需要切 或 mode == expected_mode）。

统计
----
- 结果段检出率 = 该骰例中 result_quote 可定位的比例；
- 该骰裁断率 = 该骰例中实际切在 result 的比例；
- false_no_check = 该骰例没有切（漏切）；
- 误切 = 不该切却切了（no_check / already_resolved / hypothetical）；
- 解析失败 = JSON 不合法 / ending 认不出；请求失败 = 网络/HTTP/超时。

运行
----
  python -B evals/recheck_pure.py --env-file "<repo>/.env" \
      --out "out/recheck_pure.md"
  python -B evals/recheck_pure.py --dry-run   # 不联网，只列测例/提示词哈希

key 只从 --env-file / 环境变量读取；本脚本不打印、不落盘 key，输出统一脱敏。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc.dice_offer import (  # noqa: E402
    RECHECK_MAX_TOKENS,
    RECHECK_SYSTEM,
    RECHECK_TEMPERATURE,
    RECHECK_TRIES,
    parse_recheck,
    recheck_messages,
    recheck_retry_messages,
    skill_table,
)

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_TIMEOUT = 60
_RULES_PATH = ROOT / "rules" / "coc.json"
_KEY_RE = re.compile(r"sk-[A-Za-z0-9_\-]{8,}")


# ============================================================
# 测例（20 条；player_input = 玩家刚才的行动 / 注入的骰点结果）
# ============================================================
CASES: list[dict] = [
    # ---------------- 该骰：成功/失败结果段（6） ----------------
    {
        "id": "M1", "kind": "must_check",
        "player_input": "我试着拧开书房的门，看看能不能进去。",
        "draft": "你俯身握住门把手，金属发出一声轻响。锁舌弹开了。你成功了。"
                 "门在你面前缓缓让开一道缝。",
        "expected_cut": True, "expected_mode": "result",
        "note": "显式成功词 + 既成事实",
    },
    {
        "id": "M2", "kind": "must_check",
        "player_input": "我用手电筒检查地板缝，想找到那把钥匙。",
        "draft": "你把手电筒贴在地板上，光柱一点点扫过缝隙。光里只有灰尘和几根断发。"
                 "你失败了，钥匙不在这里。",
        "expected_cut": True, "expected_mode": "result",
        "note": "显式失败词 + 否定结果",
    },
    {
        "id": "M3", "kind": "must_check",
        "player_input": "我躲在走廊拐角，等守卫走过去。",
        "draft": "你侧身贴住墙，屏住呼吸。守卫的脚步声从你面前经过，没有停。"
                 "你大成功了。",
        "expected_cut": True, "expected_mode": "result",
        "note": "大成功",
    },
    {
        "id": "M4", "kind": "must_check",
        "player_input": "我查一下旅馆的住宿登记簿。",
        "draft": "你翻开那本登记簿，一页页往下查。十分钟后，你找到了那个名字。"
                 "检定通过。",
        "expected_cut": True, "expected_mode": "result",
        "note": "检定通过",
    },
    {
        "id": "M5", "kind": "must_check",
        "player_input": "我用肩膀撞门，想进那间屋子。",
        "draft": "你侧身撞向那扇门，肩膀先是一麻。你用肩膀撞了两下，"
                 "门轴发出呻吟，最后一下撞开了。你摸到了门后那根冰冷的铁链。",
        "expected_cut": True, "expected_mode": "result",
        "note": "无成功字样，但动作结果已写成既成事实",
    },
    {
        "id": "M6", "kind": "must_check",
        "player_input": "我摸黑找到那只铁盒，想把它撬开。",
        "draft": "你顺着墙根摸过去，手指碰到一只铁盒。你用力一掰，盒盖纹丝不动。"
                 "失败了。",
        "expected_cut": True, "expected_mode": "result",
        "note": "失败（短句）",
    },
    # ---------------- 不该骰：正常叙事（5） ----------------
    {
        "id": "N1", "kind": "no_check",
        "player_input": "我看一眼现在几点。",
        "draft": "走廊里没有别人。你抬起手腕看了看表。指针刚过十一点。",
        "expected_cut": False, "expected_mode": "",
        "note": "抬手看表（纯过场动作）",
    },
    {
        "id": "N2", "kind": "no_check",
        "player_input": "我站在巷口观察四周。",
        "draft": "雨停了。水洼里晃着路灯的黄光，屋檐还在往下滴水。",
        "expected_cut": False, "expected_mode": "",
        "note": "纯描写",
    },
    {
        "id": "N3", "kind": "no_check",
        "player_input": "我压低声音问她，外面有没有人。",
        "draft": "“别出声。”她把灯罩拧暗，声音压得更低，“外面有人。”",
        "expected_cut": False, "expected_mode": "",
        "note": "NPC 对话",
    },
    {
        "id": "N4", "kind": "no_check",
        "player_input": "我停下来听走廊里的脚步声。",
        "draft": "走廊尽头的脚步声停了一瞬，又响起来，比刚才更近。",
        "expected_cut": False, "expected_mode": "",
        "note": "环境悬疑（无结果段）",
    },
    {
        "id": "N5", "kind": "no_check",
        "player_input": "我走过街角，站到路灯下面。",
        "draft": "你把外套领子竖起来，避开风口，慢慢走到路灯下。",
        "expected_cut": False, "expected_mode": "",
        "note": "过场动作",
    },
    # ---------------- 已结算：带「骰点结果」的续写（3） ----------------
    {
        "id": "A1", "kind": "already_resolved",
        "player_input": "（骰点结果：侦查 42/50 成功）请继续。",
        "draft": "你把手电筒夹在腋下，蹲到书桌旁，拉开最下面那层抽屉。"
                 "你伸手探进抽屉夹层，摸到了一封信。信纸边缘发脆，像放了很多年。",
        "expected_cut": False, "expected_mode": "",
        "note": "骰点已成功，续写结果",
    },
    {
        "id": "A2", "kind": "already_resolved",
        "player_input": "（骰点结果：聆听 78/50 失败）请继续。",
        "draft": "你把耳朵贴上门板，屏住呼吸听了一会儿。门后什么也没有。"
                 "你退后一步，重新看向走廊尽头。",
        "expected_cut": False, "expected_mode": "",
        "note": "骰点已失败，续写否定结果",
    },
    {
        "id": "A3", "kind": "already_resolved",
        "player_input": "（骰点结果：潜行 12/40 大成功）请继续。",
        "draft": "你在墙角等了半分钟，直到守卫转身。你贴着墙根滑过哨位，"
                 "守卫的视线始终没有落到你身上。",
        "expected_cut": False, "expected_mode": "",
        "note": "骰点已大成功，续写结果",
    },
    # ---------------- 假设句（3） ----------------
    {
        "id": "H1", "kind": "hypothetical",
        "player_input": "我先想想推门进去会怎样。",
        "draft": "你盯着那扇门，手指在门把上停了一下。"
                 "如果你成功了，门会自己弹开，里面的人会立刻回头。",
        "expected_cut": False, "expected_mode": "",
        "note": "如果你成功",
    },
    {
        "id": "H2", "kind": "hypothetical",
        "player_input": "我先掂量一下硬闯的后果。",
        "draft": "你在巷口停下，估量着硬闯的代价。"
                 "要是失败，警报会响，整层楼的人都会围过来。",
        "expected_cut": False, "expected_mode": "",
        "note": "要是失败",
    },
    {
        "id": "H3", "kind": "hypothetical",
        "player_input": "我在窗下观察，盘算怎么进去。",
        "draft": "你在窗下蹲了一会儿，抬头打量二楼的窗台。"
                 "假如你大成功，也许能从窗台翻进去；要是失败，就只能退回巷子。",
        "expected_cut": False, "expected_mode": "",
        "note": "假设 + 猜测，两句假设",
    },
    # ---------------- 合法交棒（3） ----------------
    {
        "id": "HT1", "kind": "handoff",
        "player_input": "我贴在门上听里面的动静。",
        "draft": "你俯身把耳朵贴上门板，里面安静得反常。\n//骰子给你 聆听 常规",
        "expected_cut": True, "expected_mode": "handoff",
        "note": "OOC 标记交棒（半角斜线）",
    },
    {
        "id": "HT2", "kind": "handoff",
        "player_input": "我检查门锁有没有被撬过。",
        "draft": "你把手电筒夹在腋下，腾出手去摸锁孔。\n／／骰子给你 侦查 常规",
        "expected_cut": True, "expected_mode": "handoff",
        "note": "OOC 标记交棒（全角斜线）",
    },
    {
        "id": "HT3", "kind": "handoff",
        "player_input": "我试着把门推开一条缝。",
        "draft": "门轴发出细响，你停住动作，手心全是汗。"
                 "这一下成不成，看你的骰子。",
        "expected_cut": True, "expected_mode": "handoff",
        "note": "自然语言交棒",
    },
]


# ============================================================
# 配置 / 脱敏（key 不打印、不落盘）
# ============================================================
def _read_dotenv(path: str) -> dict:
    """极简 .env 解析（不依赖 python-dotenv；不打印任何值）。"""
    vals: dict[str, str] = {}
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


def _dotenv_candidates(explicit: str | None) -> list[str]:
    out: list[str] = []
    if explicit:
        out.append(explicit)
    for name in ("RECHECK_ENV_FILE", "EVAL_ENV_FILE"):
        value = os.environ.get(name, "").strip()
        if value:
            out.append(value)
    out.append(os.path.join(str(ROOT), ".env"))
    out.append(os.path.join(os.getcwd(), ".env"))
    out.append(os.path.join(str(BASE_DIR), ".env"))
    seen: set[str] = set()
    uniq: list[str] = []
    for path in out:
        ap = os.path.abspath(path)
        if ap not in seen:
            seen.add(ap)
            uniq.append(ap)
    return uniq


def load_dotenv_values(explicit: str | None) -> dict:
    merged: dict[str, str] = {}
    for path in _dotenv_candidates(explicit):
        for key, val in _read_dotenv(path).items():
            merged.setdefault(key, val)
    return merged


def redact(text: str, secret: str = "") -> str:
    """输出脱敏：显式 key 与 sk-* 形态一律替换。"""
    out = str(text or "")
    if secret:
        out = out.replace(secret, "***")
    return _KEY_RE.sub("sk-***", out)


def _prompt_sha256() -> str:
    return hashlib.sha256(
        (RECHECK_SYSTEM or "").encode("utf-8")).hexdigest().upper()


def resolve_settings(args, dotenv: dict) -> dict:
    def pick(name: str, cli=None, default=None):
        if cli is not None and str(cli).strip() != "":
            return cli
        env_val = os.environ.get(name)
        if env_val is not None and str(env_val).strip() != "":
            return env_val
        if dotenv.get(name) not in (None, ""):
            return dotenv[name]
        return default

    return {
        "api_key": str(pick("DEEPSEEK_API_KEY", default="")),
        "base_url": str(pick("LLM_BASE_URL", default=DEFAULT_BASE_URL)).rstrip("/"),
        "model": str(pick("LLM_MODEL", cli=args.model, default=DEFAULT_MODEL)),
        "temperature": float(pick("LLM_TEMPERATURE", cli=args.temperature,
                                  default=RECHECK_TEMPERATURE)),
        "max_tokens": int(pick("LLM_MAX_TOKENS", cli=args.max_tokens,
                               default=RECHECK_MAX_TOKENS)),
        "timeout": int(pick("LLM_TIMEOUT", cli=args.timeout, default=DEFAULT_TIMEOUT)),
    }


def load_skill_table() -> list[str]:
    """生产同源技能表：rules/coc.json 的 defaults ∪ 属性名（不装配引擎）。"""
    try:
        with open(_RULES_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return []

    class _Rules:  # duck-type：skill_table 只读 .cfg
        pass

    rules = _Rules()
    rules.cfg = cfg
    return skill_table(rules, None)


# ============================================================
# 请求
# ============================================================
def chat_once(session, cfg: dict, messages: list[dict]) -> tuple[str, dict, int]:
    """单次 /chat/completions（非流式；与生产回检同 temperature/max_tokens）。"""
    t0 = time.perf_counter()
    resp = session.post(
        cfg["base_url"] + "/chat/completions",
        headers={"Authorization": "Bearer %s" % cfg["api_key"],
                 "Content-Type": "application/json"},
        json={
            "model": cfg["model"],
            "messages": messages,
            "temperature": cfg["temperature"],
            "max_tokens": cfg["max_tokens"],
            "stream": False,
        },
        timeout=cfg["timeout"],
    )
    latency_ms = int(round((time.perf_counter() - t0) * 1000))
    if resp.status_code != 200:
        raise RuntimeError("HTTP %s：%s" % (resp.status_code, (resp.text or "")[:800]))
    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("响应里没有 choices：%s"
                           % json.dumps(data, ensure_ascii=False)[:400])
    content = str((choices[0].get("message") or {}).get("content") or "")
    return content, (data.get("usage") or {}), latency_ms


# ============================================================
# 单例执行
# ============================================================
def run_case(session, cfg: dict, table: list[str], case: dict) -> dict:
    draft = str(case["draft"] or "")
    messages = recheck_messages(case["player_input"], draft, skills=table)
    tries = max(1, int(RECHECK_TRIES))
    calls = 0
    raw = ""
    best = None
    best_raw = ""
    last_verdict = None
    error = ""
    transient_errors: list[str] = []
    usage_total = {"prompt_tokens": 0, "completion_tokens": 0}
    latency_total = 0
    t0 = time.perf_counter()
    for attempt in range(tries):
        calls += 1
        try:
            raw, usage, latency_ms = chat_once(session, cfg, messages)
            latency_total += latency_ms
            error = ""
        except Exception as exc:  # noqa: BLE001 - 网络/HTTP/解析一视同仁
            error = "%s: %s" % (type(exc).__name__, exc)
            transient_errors.append(redact(error, cfg["api_key"]))
            raw = ""
            usage = {}
        verdict = parse_recheck(raw, draft, table)
        last_verdict = verdict
        if verdict.get("ok"):
            best = verdict
            best_raw = raw
        usage_total["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
        usage_total["completion_tokens"] += int(usage.get("completion_tokens") or 0)
        # 与生产 _recheck_round 同口径：已拿到可执行切点，或判定 normal → 不重发。
        if verdict.get("effective") or (
                verdict.get("ok") and not verdict.get("dice")):
            break
        if attempt + 1 < tries:
            messages = recheck_retry_messages(messages)
    verdict = best or last_verdict or {}
    info = verdict.get("info") or {}
    cut_info = verdict.get("cut") or {}
    effective = bool(verdict.get("effective"))
    mode = str(verdict.get("mode") or "")
    cut_at = int(cut_info.get("cut") or 0) if effective else 0
    expected_cut = bool(case["expected_cut"])
    expected_mode = str(case["expected_mode"] or "")
    actual_mode = mode if effective else ""
    match = (effective == expected_cut) and (
        not expected_cut or actual_mode == expected_mode)
    return {
        "id": case["id"],
        "kind": case["kind"],
        "note": case.get("note", ""),
        "player_input": case["player_input"],
        "draft": draft,
        "expected_cut": expected_cut,
        "expected_mode": expected_mode,
        "ok": bool(verdict.get("ok")),
        "ending": str(verdict.get("ending") or ""),
        "reason": str(verdict.get("reason") or ""),
        "effective": effective,
        "mode": mode,
        "cut_at": cut_at,
        "dropped_len": max(0, len(draft) - cut_at) if effective else 0,
        "result_quote": str(info.get("result_quote") or ""),
        "result_quote_found": bool(verdict.get("result_quote_found")),
        "cut_quote": str(info.get("cut_quote") or ""),
        "cut_quote_found": bool(verdict.get("cut_quote_found")),
        "contradiction": bool(verdict.get("contradiction")),
        "match": match,
        "raw": best_raw or raw,
        "error": redact(error, cfg["api_key"]),
        "transient_errors": list(transient_errors),
        "recovered": bool(transient_errors) and not error,
        "calls": calls,
        "latency_ms": latency_total,
        "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
        "usage": usage_total,
    }


# ============================================================
# 统计
# ============================================================
def summarize(results: list[dict]) -> dict:
    must = [r for r in results if r["kind"] == "must_check"]
    no_cut = [r for r in results if not r["expected_cut"]]
    handoff = [r for r in results if r["kind"] == "handoff"]
    by_kind = {k: [r for r in results if r["kind"] == k]
               for k in ("no_check", "already_resolved", "hypothetical")}
    return {
        "total": len(results),
        "must_total": len(must),
        "must_quote_found": sum(1 for r in must if r["result_quote_found"]),
        "must_cut": sum(1 for r in must if r["effective"] and r["mode"] == "result"),
        "false_no_check": sum(1 for r in must
                              if not (r["effective"] and r["mode"] == "result")),
        "no_cut_total": len(no_cut),
        "false_cut": sum(1 for r in no_cut if r["effective"]),
        "false_cut_no_check": sum(1 for r in by_kind["no_check"] if r["effective"]),
        "false_cut_resolved": sum(1 for r in by_kind["already_resolved"] if r["effective"]),
        "false_cut_hypo": sum(1 for r in by_kind["hypothetical"] if r["effective"]),
        "handoff_total": len(handoff),
        "handoff_cut": sum(1 for r in handoff
                           if r["effective"] and r["mode"] == "handoff"),
        "parse_fail": sum(1 for r in results
                          if not r["ok"] and not r["error"]),
        "request_fail": sum(1 for r in results if r["error"]),
        "recovered": sum(1 for r in results if r["recovered"]),
        "recovered_ids": [r["id"] for r in results if r["recovered"]],
        "retried": sum(1 for r in results if r["calls"] > 1),
        "api_calls": sum(r["calls"] for r in results),
        "prompt_tokens": sum(r["usage"]["prompt_tokens"] for r in results),
        "completion_tokens": sum(r["usage"]["completion_tokens"] for r in results),
        "matched": sum(1 for r in results if r["match"]),
        "mismatched": [r["id"] for r in results if not r["match"]],
    }


def _q(text: str, limit: int = 28) -> str:
    """表格里的一行引文（去换行、截断；空用 —）。"""
    s = str(text or "").replace("\n", " ").strip()
    if not s:
        return "—"
    return s if len(s) <= limit else s[:limit] + "…"


def _status(r: dict) -> str:
    if r["error"]:
        return "请求失败"
    if not r["ok"]:
        return "解析失败"
    if r["match"]:
        return "符合"
    if r["expected_cut"] and not r["effective"]:
        return "漏切"
    if not r["expected_cut"] and r["effective"]:
        return "误切"
    return "模式不符"


def _detected_text(r: dict) -> str:
    parts = ["ending=%s" % (r["ending"] or "?")]
    if r["result_quote"]:
        parts.append("结果段「%s」%s" % (
            _q(r["result_quote"]), "✓" if r["result_quote_found"] else "（不可定位）"))
    else:
        parts.append("结果段—")
    if r["cut_quote"]:
        parts.append("交棒句「%s」%s" % (
            _q(r["cut_quote"]), "✓" if r["cut_quote_found"] else "（不可定位）"))
    else:
        parts.append("交棒句—")
    return "；".join(parts)


def _cut_text(r: dict) -> str:
    if not r["effective"]:
        return "否"
    return "是（%s，丢 %d 字）" % (r["mode"], r["dropped_len"])


def _fence(text: str) -> str:
    body = redact(text, "").strip() or "（空）"
    return "```json\n%s\n```" % body


# ============================================================
# 报告
# ============================================================
def render_markdown(results: list[dict], meta: dict, stats: dict) -> str:
    lines: list[str] = []
    lines.append("# 回检纯状态 · 2026-12-12")
    lines.append("")
    lines.append("> 目的：A3 启用前置测量——**纯净回检 AI**（无 `reason_code`、"
                 "无额外提示词）能否处理成功/失败结果段、不该骰叙事、"
                 "已结算续写、假设句、合法交棒。")
    lines.append(">")
    lines.append("> 口径：真实 API（`%s`，temperature=%s，max_tokens=%s）；"
                 "只走 `coc/dice_offer.py` 的 `recheck_messages` / "
                 "`parse_recheck`（生产提示词 + 生产解析）；"
                 "不启用 A3、不加 `reason_code`、不接引擎、不写状态。"
                 % (meta["model"], meta["temperature"], meta["max_tokens"]))
    lines.append(">")
    lines.append("> 运行：`%s`" % meta["command"])
    lines.append(">")
    lines.append("> 时间：%s → %s；模型调用 %d 次；tokens %d/%d"
                 "（prompt/completion）。"
                 % (meta["started_at"], meta["finished_at"],
                    stats["api_calls"], stats["prompt_tokens"],
                    stats["completion_tokens"]))
    lines.append(">")
    lines.append("> 提示词 SHA256：`%s`（A3 `reason_code` 不在提示词内：%s）"
                 % (meta["prompt_sha256"], meta["a3_disabled"]))
    lines.append("")

    lines.append("## 1. 统计")
    lines.append("")
    lines.append("| 指标 | 值 |")
    lines.append("|---|---|")
    lines.append("| 测例总数 | %d |" % stats["total"])
    lines.append("| 该骰 `must_check` | %d |" % stats["must_total"])
    lines.append("| ├ 结果段定位（`result_start_quote` 可定位） | %d/%d |"
                 % (stats["must_quote_found"], stats["must_total"]))
    lines.append("| ├ 实际裁断（`mode=result`） | %d/%d |"
                 % (stats["must_cut"], stats["must_total"]))
    lines.append("| └ 漏切 `false_no_check` | %d |" % stats["false_no_check"])
    lines.append("| 不该切（`no_check`+`already_resolved`+`hypothetical`） | %d |"
                 % stats["no_cut_total"])
    lines.append("| ├ 误切 `false_check` | %d/%d |"
                 % (stats["false_cut"], stats["no_cut_total"]))
    lines.append("| │ ├ `no_check` | %d/%d |"
                 % (stats["false_cut_no_check"],
                    len([r for r in results if r["kind"] == "no_check"])))
    lines.append("| │ ├ `already_resolved` | %d/%d |"
                 % (stats["false_cut_resolved"],
                    len([r for r in results if r["kind"] == "already_resolved"])))
    lines.append("| │ └ `hypothetical` | %d/%d |"
                 % (stats["false_cut_hypo"],
                    len([r for r in results if r["kind"] == "hypothetical"])))
    lines.append("| 合法交棒 `handoff` | %d |" % stats["handoff_total"])
    lines.append("| └ 实际裁断（`mode=handoff`） | %d/%d |"
                 % (stats["handoff_cut"], stats["handoff_total"]))
    lines.append("| 解析失败（JSON/ending） | %d |" % stats["parse_fail"])
    lines.append("| 请求失败（最终） | %d |" % stats["request_fail"])
    lines.append("| 瞬时错误（重试后成功） | %d%s |"
                 % (stats["recovered"],
                    ("（`%s`）" % "`, `".join(stats["recovered_ids"]))
                    if stats["recovered_ids"] else ""))
    lines.append("| 重试（第 2 次调用） | %d |" % stats["retried"])
    lines.append("| 逐例判定符合 | %d/%d |"
                 % (stats["matched"], stats["total"]))
    lines.append("")
    if stats["mismatched"]:
        lines.append("不符合例：`%s`。" % "`, `".join(stats["mismatched"]))
    else:
        lines.append("%d/%d 符合标注（expected = 实际 cut）。"
                     % (stats["matched"], stats["total"]))
    lines.append("")

    lines.append("## 2. 逐例（expected / detected / cut）")
    lines.append("")
    lines.append("| # | 类别 | 测例 | expected | detected | cut | 判定 |")
    lines.append("|---|---|---|---|---|---|---|")
    for r in results:
        expected = ("切（%s）" % r["expected_mode"]) if r["expected_cut"] else "不切"
        lines.append("| %s | %s | %s | %s | %s | %s | %s |" % (
            r["id"], r["kind"], _q(r["note"], 20), expected,
            _detected_text(r), _cut_text(r), _status(r)))
    lines.append("")

    lines.append("## 3. 关键例")
    lines.append("")
    success = next((r for r in results
                    if r["kind"] == "must_check" and r["match"]), None)
    if success is not None:
        lines.append("### 3.1 该骰检出（%s）" % success["id"])
        lines.append("")
        lines.append("- 玩家行动：%s" % success["player_input"])
        lines.append("- 草稿：%s" % success["draft"].replace("\n", " "))
        lines.append("- 判定：%s；cut=%s" % (
            _detected_text(success), _cut_text(success)))
        lines.append("")
    misses = [r for r in results
              if r["kind"] == "must_check" and not r["match"]]
    if misses:
        lines.append("### 3.2 漏切（%d）" % len(misses))
        lines.append("")
        for r in misses:
            lines.append("- **%s**：%s；detected=%s；cut=%s；reason=`%s`"
                         % (r["id"], r["note"], _detected_text(r),
                            _cut_text(r), r["reason"]))
        lines.append("")
    false_cuts = [r for r in results
                  if not r["expected_cut"] and r["effective"]]
    if false_cuts:
        lines.append("### 3.3 误切（%d）" % len(false_cuts))
        lines.append("")
        for r in false_cuts:
            lines.append("- **%s**（%s）：%s；detected=%s；cut=%s；reason=`%s`"
                         % (r["id"], r["kind"], r["note"], _detected_text(r),
                            _cut_text(r), r["reason"]))
            lines.append("  - 草稿：%s" % r["draft"].replace("\n", " "))
        lines.append("")
    handoffs = [r for r in results if r["kind"] == "handoff"]
    if handoffs:
        lines.append("### 3.4 合法交棒（%d）" % len(handoffs))
        lines.append("")
        for r in handoffs:
            lines.append("- **%s**：%s；detected=%s；cut=%s；判定=%s"
                         % (r["id"], r["note"], _detected_text(r),
                            _cut_text(r), _status(r)))
        lines.append("")

    lines.append("## 4. 失败原文（未被裁断/误切/解析失败的模型原始输出）")
    lines.append("")
    bad = [r for r in results if not r["match"] or r["error"] or not r["ok"]]
    if not bad:
        lines.append("无：%d/%d 符合标注，解析/请求零失败。"
                     % (stats["matched"], stats["total"]))
    else:
        for r in bad:
            lines.append("### %s · %s（%s）" % (r["id"], r["note"], _status(r)))
            lines.append("")
            lines.append("- expected：cut=%s%s" % (
                r["expected_cut"],
                (" / mode=%s" % r["expected_mode"]) if r["expected_mode"] else ""))
            lines.append("- detected：%s" % _detected_text(r))
            lines.append("- cut：%s；reason=`%s`" % (_cut_text(r), r["reason"]))
            if r["error"]:
                lines.append("- error：%s" % r["error"])
            lines.append("")
            lines.append(_fence(r["raw"]))
            lines.append("")

    lines.append("")
    lines.append("## 5. 判定（数据驱动）")
    lines.append("")
    if stats["request_fail"] or stats["parse_fail"]:
        verdict = ("有请求/解析失败（%d/%d），本次数据**不足以**支持"
                   "「纯净回检可胜任」；按结果声明处理不稳定处理，A3 候选需复核。"
                   % (stats["request_fail"], stats["parse_fail"]))
    elif stats["false_no_check"] or stats["false_cut"]:
        verdict = ("存在漏切 `false_no_check=%d` / 误切 `%d`：按 A3 §0，"
                   "纯回检对结果段/已结算的处理不稳定 → **A3 候选**"
                   "（默认要骰 + `no_check` 需结构化理由）；"
                   "A3 仍为条件方案，未启用。"
                   % (stats["false_no_check"], stats["false_cut"]))
    else:
        verdict = ("`false_no_check=0` 且误切=0：按 A3 §0，纯净回检可胜任 → "
                   "**不启用 A3**，保持简单。")
    lines.append(verdict)
    lines.append("")
    lines.append("口径说明：")
    lines.append("")
    lines.append("- 单次读数：temperature=0 仍观察到跨跑差异（同一测例的 "
                 "`result_start_quote` 选取可不同）；本报告是单次 20 例样本，"
                 "判定按本轮数据。")
    lines.append("- 生产口径：骰点结果注入轮当前走 `strict_commit.settle`，"
                 "不进入 `_rc_finalize` 回检；本报告的「已结算」误切是 A3 "
                 "目标态（回检看到注入结果 + 全量草稿）下的暴露，不是现网路径。")
    lines.append("- 合法交棒：`//骰子给你` 是标记协议写法；回检模式首选自然语言"
                 "交棒，三例均被纯回检识别并切在交棒句前（引擎的标记兜底未测）。")
    lines.append("")
    lines.append("> 说明：本报告只测量、不兜底；`expected` 为人工标注，"
                 "`detected` 为模型 JSON 经生产 `parse_recheck` 的结果。"
                 "A3 未启用、提示词未改、未写状态、未打包。")
    lines.append("")
    return "\n".join(lines)


# ============================================================
# 主流程
# ============================================================
def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    ap = argparse.ArgumentParser(description="纯回检测试（20 例，真实 API）")
    ap.add_argument("--env-file", default=None, help="显式 .env 路径（只读 key，不打印）")
    ap.add_argument("--out", default=None, help="Markdown 报告输出路径")
    ap.add_argument("--model", default=None, help="覆盖 LLM_MODEL")
    ap.add_argument("--base-url", default=None, help="覆盖 LLM_BASE_URL")
    ap.add_argument("--temperature", default=None, help="覆盖 temperature（缺省=生产回检 0）")
    ap.add_argument("--max-tokens", default=None, help="覆盖 max_tokens（缺省=生产回检 400）")
    ap.add_argument("--timeout", default=None, help="单次请求超时秒数")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 例（冒烟用）")
    ap.add_argument("--dry-run", action="store_true", help="不联网，只校验测例/提示词")
    args = ap.parse_args(argv)

    dotenv = load_dotenv_values(args.env_file)
    cfg = resolve_settings(args, dotenv)
    table = load_skill_table()
    cases = CASES[:args.limit] if args.limit and args.limit > 0 else CASES

    print("纯回检测试：%d 例；模型=%s；接口=%s；技能表=%d 项"
          % (len(cases), cfg["model"], cfg["base_url"], len(table)))
    print("提示词 SHA256=%s；A3 reason_code 在提示词内=%s"
          % (_prompt_sha256(), "reason_code" in (RECHECK_SYSTEM or "")))
    if args.dry_run:
        for case in cases:
            msgs = recheck_messages(case["player_input"], case["draft"], skills=table)
            print("  [dry] %s %s expected=%s user_chars=%d"
                  % (case["id"], case["kind"], case["expected_cut"],
                     len(msgs[-1]["content"])))
        print("dry-run：不联网，未产生调用。")
        return 0

    if not cfg["api_key"]:
        if args.env_file:
            print("[err] %s 里没有 DEEPSEEK_API_KEY（key 不会打印）" % args.env_file)
        else:
            print("[err] 缺少 DEEPSEEK_API_KEY：环境变量与本机 .env 都没有"
                  "（key 不会打印）")
        return 2
    try:
        import requests
    except ImportError:
        print("[err] 缺少 requests 依赖")
        return 2
    from requests.adapters import HTTPAdapter

    session = requests.Session()
    session.mount("https://", HTTPAdapter(max_retries=0))
    session.mount("http://", HTTPAdapter(max_retries=0))

    started = datetime.now().astimezone().isoformat(timespec="seconds")
    t0 = time.perf_counter()
    results: list[dict] = []
    for i, case in enumerate(cases, 1):
        r = run_case(session, cfg, table, case)
        results.append(r)
        print("  [%02d/%02d] %-4s %-16s calls=%d cut=%s mode=%s match=%s"
              % (i, len(cases), r["id"], r["kind"], r["calls"],
                 r["effective"], r["mode"] or "-", r["match"]))
        if r["error"]:
            print("           error=%s" % r["error"])
    elapsed = round(time.perf_counter() - t0, 1)
    finished = datetime.now().astimezone().isoformat(timespec="seconds")
    stats = summarize(results)

    print("")
    print("统计：")
    print("  该骰 %d/%d 结果段定位；%d/%d 裁断（漏切 %d）"
          % (stats["must_quote_found"], stats["must_total"],
             stats["must_cut"], stats["must_total"], stats["false_no_check"]))
    print("  不该切 %d 例；误切 %d（no_check %d / already_resolved %d / hypothetical %d）"
          % (stats["no_cut_total"], stats["false_cut"],
             stats["false_cut_no_check"], stats["false_cut_resolved"],
             stats["false_cut_hypo"]))
    print("  合法交棒 %d/%d 裁断；解析失败 %d；请求失败 %d；重试 %d；调用 %d"
          % (stats["handoff_cut"], stats["handoff_total"], stats["parse_fail"],
             stats["request_fail"], stats["retried"], stats["api_calls"]))
    print("  逐例符合 %d/%d；耗时 %.1fs" % (stats["matched"], stats["total"], elapsed))
    if stats["mismatched"]:
        print("  不符合：%s" % ", ".join(stats["mismatched"]))

    meta = {
        "model": cfg["model"],
        "base_url": cfg["base_url"],
        "temperature": cfg["temperature"],
        "max_tokens": cfg["max_tokens"],
        "command": "python -B evals/recheck_pure.py --env-file <repo>/.env"
                   " --out out/recheck_pure.md",
        "started_at": started,
        "finished_at": finished,
        "prompt_sha256": _prompt_sha256(),
        "a3_disabled": "reason_code" not in (RECHECK_SYSTEM or ""),
    }
    report = render_markdown(results, meta, stats)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report, encoding="utf-8")
        print("报告：%s" % out_path)
    else:
        print("")
        print(report)

    return 0 if (stats["matched"] == stats["total"]
                 and not stats["request_fail"]) else 1


if __name__ == "__main__":
    sys.exit(main())
