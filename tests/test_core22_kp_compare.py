# -*- coding: utf-8 -*-
"""核心22 KP叙事对照
================================================================================


对照设计
--------
- 两臂：
  * ``baseline_A``：只启用 A 组 11 个状态记忆模块（B/C 关、4 封存关）；
  * ``reference_core22``：核心 22 参考（A 11 + B 8 + C 3 全开、4 封存关）。
- 固定 10 条玩家输入，每臂各跑 10 轮（1 轮 1 条，离线 Mock LLM，不调外部 API）。
- 模块开关按 ``config.MODULE_DEFAULTS`` 口径设置（**不把 26 个模块简单全 True**）：
  参考臂=默认表（22 开/4 关），基线臂=默认表再只保留 A 组。
- 两臂 feature 开关都清回默认口径（不混入 R5），只让模块集合成为变量。
- 两臂同一起点随机种子（``RANDOM_SEED``），只影响随机模块/骰/Mock 叙事抽样，
  不改产品随机语义；目的是让对照可复跑。

每轮记录（由只读探针旁挂，不改引擎/模块/提示词）
------------------------------------------------
- 隐藏指令（control 层，来自总线约束仲裁）：数量、来源、优先级、文本长度、全文；
  另记本轮 ``add_constraint(kind="hidden")`` 申报数（含轮末入池下轮消费的）。
- 注入上下文长度：本轮所有 ``assembler.inject`` 条数与字符数、各层分布、
  组装后 messages 字符数、实际 LLM（有 tools 的主 KP 调用）上下文最大字符数。
- 强制调用：``require_tool`` 声明、``take_required_tool`` 取用、
  ``stream_chat(tool_choice=...)`` 实际传入；以及工具事件名。
- 异常 / 完成：``done`` 事件数、``error`` 事件原文、未捕获异常原文、
  轮末状态（status/empty_output/soft_failure）、模块健康报告（熔断/失败计数）。
- 重复注入 / 明显矛盾 / 「替 KP 决定叙事」候选：只记录，不当作修复目标。

本轮只新增测试，不改产品/提示词/默认；不迁移钩子/工具；不跑 50；不打包。
发现真实缺陷只记录失败原文，不顺手修。

运行：``python -X utf8 -B tests/test_core22_kp_compare.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则 / AI 判断权保留：程序只做观测与机械扫描，判断叙事是否被替代留给数据；
· 开关法：两臂都能显式开关 B/C；封存 4 个始终关闭；
· 完成 = 物理闭环：每轮记录必须能被真实引擎事件与注入探针证伪；
· 有序度 / 剃刀：只加测试旁挂探针，不新增产品机制。
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import sys
import tempfile
import traceback
from collections import Counter
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ---- 固定为离线 Mock + 默认 feature 口径（清外部 shell 带进来的覆盖）----
os.environ["ENGINE_MOCK"] = "1"
_ENV_SWITCHES = (
    "TOOL_TWO_PHASE_ENABLED",
    "FACT_WRITEBACK_ENABLED", "FACT_COMMIT_ENABLED", "ADJUDICATION_ENABLED",
    "SCENE_SCOPED_ENTITIES", "LOC_INTENT_PIPELINE",
    "COC_STAGE_PIPELINE", "STATE_OWNER_AUDIT", "STATE_OWNER_ENFORCE",
    "NPC_BEHAVIOR_UNLOCK", "KP_READONLY", "UNSUPPORTED_ENTRY_REPAIR_ENABLED",
    "CONTENT_SAMPLE_ENABLED",
)
for _name in _ENV_SWITCHES:
    os.environ.pop(_name, None)

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.llm_client import LLMClient  # noqa: E402
from coc import coc_mock  # noqa: E402
from coc.assembly import build_coc_engine  # noqa: E402
from coc.module_registry import MODULE_CLASSES  # noqa: E402

# 核心 22（A 11 / B 8 / C 3），依据流程 §1。
CORE_A = (
    "module_config_parser", "world_foundation_slice", "time_flow", "clue_chain",
    "structured_extraction", "player_imprint", "npc_behavior", "social_rapport",
    "world_update", "tag_settling", "contact_log",
)
CORE_B = (
    "check_trigger", "chaos_seed", "undercurrent", "major_event",
    "threat_rhythm", "wild_reversal", "consistency_check", "persona_silhouette",
)
CORE_C = ("theme_consistency", "entity_whitelist", "personality_mimicry")
CORE22 = CORE_A + CORE_B + CORE_C
SEALED = (
    "player_state_awareness", "emotional_response", "absurdity_check",
    "personality_mask",
)

# 固定 10 条输入（混合：查看/移动/调查/询问/年份季节/拿取/放置/线索/回忆）。
INPUTS = (
    "我看看四周。",
    "我继续走。",
    "我翻找抽屉里的东西。",
    "我询问老板娘关于昨晚的事。",
    "现在是什么年份？什么季节？",
    "我拿起桌上的黄铜钥匙。",
    "我把钥匙放进口袋里。",
    "我仔细检查地板上的血迹。",
    "我试着回忆叔父信里提到的地址。",
    "我推门走进走廊深处。",
)
ROUNDS = 10
# 两臂同一起点的随机种子（chaos_seed/wild_reversal/undercurrent/规则骰/Mock 叙事
# 都用全局 random；固定 seed 让本对照可复跑，不改变任何产品随机语义）。
RANDOM_SEED = 20260101
# 改为注入叙事要求 + 后台 world.time_context 抽取，不再有强制工具调用。
EXPECTED_FORCED = ()

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 1200) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def _tree_runtime_files() -> tuple[list[str], list[str], list[str]]:
    """运行前后对照：logs/saves 运行时文件 + pyc/__pycache__。"""
    logs = sorted(str(p) for p in (ROOT / "logs").rglob("*") if p.is_file()) \
        if (ROOT / "logs").exists() else []
    saves = sorted(str(p) for p in (ROOT / "saves").rglob("*") if p.is_file()) \
        if (ROOT / "saves").exists() else []
    pyc = sorted(str(p) for p in ROOT.rglob("*")
                 if p.name == "__pycache__" or p.suffix in (".pyc", ".pyo"))
    return logs, saves, pyc


# ============================================================
# 只读旁挂探针（只监视/记录，不改引擎语义）
# ============================================================
def _messages_metrics(messages) -> dict:
    total = 0
    system = 0
    by_role: dict[str, int] = {}
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        c = m.get("content")
        if isinstance(c, str):
            n = len(c)
        else:
            n = len(json.dumps(c, ensure_ascii=False, default=str))
        total += n
        role = str(m.get("role", "?"))
        by_role[role] = by_role.get(role, 0) + n
        if role == "system":
            system += n
    return {"chars": total, "system_chars": system,
            "messages": len(messages or []), "by_role": by_role}


def _tool_choice_name(tc):
    if tc is None:
        return None
    if isinstance(tc, dict):
        fn = tc.get("function") or {}
        return str(fn.get("name") or tc.get("name") or "") or None
    return str(tc) or None


class RoundProbe:
    """旁挂记录：每轮注入 / 隐藏指令 / 强制调用 / LLM 上下文。"""

    def __init__(self, engine) -> None:
        self.engine = engine
        self.round_no = 0
        self.active = False
        self.player_input = ""
        self._reset()
        self._wrap()

    def _reset(self) -> None:
        self.injections: list[dict] = []
        self.constraints_added: list[dict] = []
        self.required: list[dict] = []
        self.taken: list[dict] = []
        self.llm_calls: list[dict] = []
        self.assemble_calls: list[dict] = []

    def _wrap(self) -> None:
        engine = self.engine
        orig_inject = engine.assembler.inject

        def inject(layer, content, priority=5, source="program", round_no=0):
            if self.active:
                text = str(content or "")
                self.injections.append({
                    "layer": layer, "source": source, "priority": priority,
                    "chars": len(text), "content": text,
                })
            return orig_inject(layer, content, priority=priority,
                               source=source, round_no=round_no)

        engine.assembler.inject = inject

        orig_add = engine.bus.add_constraint

        def add_constraint(source, priority, kind, content, session_id=None):
            if self.active:
                text = str(content or "")
                self.constraints_added.append({
                    "source": source, "priority": priority, "kind": kind,
                    "chars": len(text), "content": text,
                })
            return orig_add(source, priority, kind, content,
                            session_id=session_id)

        engine.bus.add_constraint = add_constraint

        orig_require = engine.gateway.require_tool

        def require_tool(name):
            if self.active:
                self.required.append({"tool": str(name), "round": self.round_no})
            return orig_require(name)

        engine.gateway.require_tool = require_tool

        orig_take = engine.gateway.take_required_tool

        def take_required_tool():
            name = orig_take()
            if self.active and name:
                self.taken.append({"tool": str(name), "round": self.round_no})
            return name

        engine.gateway.take_required_tool = take_required_tool

        orig_assemble = engine.assembler.assemble

        def assemble(history, player_input, perspective=None):
            messages = orig_assemble(history, player_input, perspective)
            if self.active:
                self.assemble_calls.append(_messages_metrics(messages))
            return messages

        engine.assembler.assemble = assemble

        orig_stream = engine.llm.stream_chat

        def stream_chat(*args, **kwargs):
            messages = args[0] if args else kwargs.get("messages")
            tools = args[1] if len(args) > 1 else kwargs.get("tools")
            tc = kwargs.get("tool_choice")
            if tc is None and len(args) >= 8:
                tc = args[7]
            if self.active:
                metrics = _messages_metrics(messages or [])
                self.llm_calls.append({
                    "has_tools": bool(tools),
                    "tool_choice": _tool_choice_name(tc),
                    "tool_choice_present": tc is not None,
                    **metrics,
                })
            return orig_stream(*args, **kwargs)

        engine.llm.stream_chat = stream_chat

    def begin(self, round_no: int, player_input: str) -> None:
        self.round_no = int(round_no)
        self.player_input = player_input
        self._reset()
        self.active = True

    def finish(self) -> dict:
        self.active = False
        return {
            "injections": list(self.injections),
            "constraints_added": list(self.constraints_added),
            "required": list(self.required),
            "taken": list(self.taken),
            "llm_calls": list(self.llm_calls),
            "assemble_calls": list(self.assemble_calls),
        }


# ============================================================
# 机械扫描：重复 / 明显矛盾 / 替 KP 决定叙事候选（只记录）
# ============================================================
def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def _count_by(items, key) -> dict:
    c = Counter(str(it.get(key)) if isinstance(it, dict) else str(it)
                for it in items)
    return dict(sorted(c.items(), key=lambda kv: kv[0]))


_FORBID_WORDS = ("不要", "禁止", "不得", "勿", "无需", "不必", "避免",
                 "不可", "不能", "别")
_REQUIRE_WORDS = ("必须", "务必", "请", "先", "立即", "立刻", "应",
                  "需要", "记得", "只能", "一定要")
_ACTION_KEYS = ("检定", "骰子", "掷骰", "登记", "线索", "实体")


def _tool_keys(tool_names: list[str]) -> list[str]:
    keys: list[str] = []
    for n in tool_names:
        keys.append(n)
        if n.startswith("gen__") or n.startswith("coc__") or n.startswith("trunk__"):
            short = n.split("__", 1)[1]
            if short and short not in keys:
                keys.append(short)
    for k in _ACTION_KEYS:
        if k not in keys:
            keys.append(k)
    return keys


def _instruction_polarity(text: str, key: str) -> str | None:
    for clause in re.split(r"[。；;\n]", str(text or "")):
        if key not in clause:
            continue
        if any(w in clause for w in _FORBID_WORDS):
            return "forbid"
        if any(w in clause for w in _REQUIRE_WORDS):
            return "require"
    return None


_HARD_OUTCOME_RE = re.compile(
    r"(?:必须|务必|强制|只能|一律)[^。；\n]{0,20}"
    r"(?:发生|爆发|降临|死亡|失败|成功|结局|走向|结果|决定|"
    r"让[^。；\n]{0,10}(?:发生|出现|降临|死亡|成功|失败))"
    r"|(?:剧情|叙事|故事)[^。；\n]{0,12}(?:必须|务必|只能|应当|一定要)"
    r"|(?:代替|替|代)[^。；\n]{0,6}(?:KP|玩家)[^。；\n]{0,8}(?:决定|选择|判断|裁决)"
)
_KP_DISCRETION_MARKERS = ("由你决定", "由你判断", "由你结合", "由你", "是否",
                          "允许", "可以", "候选", "建议", "可能", "可择机",
                          "若", "临场判断")

# 同事实提取（用于机械识别“同一事实换措辞重复注入”/“同事实值冲突”）。
_FACT_PATTERNS = (
    ("tone", re.compile(r"叙事基调[：:]\s*([^\s，。；（）()\n]+)")),
    ("atmosphere", re.compile(r"氛围词[：:「『]\s*([^。，；、」』）)\s\n]+)")),
    ("chaos_seed", re.compile(r"混沌种子已落定[：:]\s*(\d+)")),
    ("chaos_tendency",
     re.compile(r"(?:整体事件倾向|本轮按倾向演绎)[：:]\s*([^。；\n]+)")),
    ("time", re.compile(r"第(\d+)天\s*([^\s（(。，；]+)")),
    ("check_candidates", re.compile(r"可能涉及[：:]\s*([^。\n]+)")),
)


def _extract_facts(text: str) -> list[tuple[str, str]]:
    facts: list[tuple[str, str]] = []
    for key, pat in _FACT_PATTERNS:
        for m in pat.finditer(str(text or "")):
            if key == "time":
                facts.append((key, f"第{m.group(1)}天 {m.group(2)}"))
            else:
                facts.append((key, m.group(1).strip()))
    return facts


def scan_rounds(rounds: list[dict], tool_names: list[str]) -> dict:
    """同轮重复 / 跨轮重复 / 同事实重复或值冲突 / 极性矛盾 / 叙事裁决候选。"""
    duplicates: list[dict] = []
    contradictions: list[dict] = []
    hard_outcomes: list[dict] = []
    discretion = 0
    controls_total = 0
    keys = _tool_keys(tool_names)

    for rec in rounds:
        # 1) 同轮重复注入（同归一化文本；排除 static 提示词本体）
        seen: dict[str, list[dict]] = {}
        for inj in rec.get("injections", []):
            if inj.get("layer") == "static":
                continue
            seen.setdefault(_norm(inj.get("content", "")), []).append(inj)
        for norm_text, group in seen.items():
            if norm_text and len(group) > 1:
                duplicates.append({
                    "round": rec.get("round"),
                    "kind": "same_round_duplicate",
                    "count": len(group),
                    "entries": [{
                        "layer": g.get("layer"), "source": g.get("source"),
                        "priority": g.get("priority"), "chars": g.get("chars"),
                        "content_head": str(g.get("content", ""))[:80],
                    } for g in group],
                })

        # 1b) 同事实换措辞重复注入 / 同事实值冲突（control 层）
        fact_groups: dict[str, list[tuple[str, dict]]] = {}
        for inj in rec.get("injections", []):
            if inj.get("layer") != "control":
                continue
            for fact_key, fact_val in _extract_facts(inj.get("content", "")):
                fact_groups.setdefault(fact_key, []).append((fact_val, inj))
        for fact_key, items in fact_groups.items():
            by_val: dict[str, list[dict]] = {}
            for val, inj in items:
                by_val.setdefault(val, []).append(inj)
            if len(by_val) > 1:
                contradictions.append({
                    "round": rec.get("round"),
                    "kind": "same_fact_value_conflict",
                    "fact_key": fact_key,
                    "values": sorted(by_val),
                })
            for val, group in by_val.items():
                if len(group) < 2:
                    continue
                if len({_norm(g.get("content", "")) for g in group}) <= 1:
                    continue      # 同文重复已由 same_round_duplicate 记录
                duplicates.append({
                    "round": rec.get("round"),
                    "kind": "same_fact_duplicate",
                    "fact_key": fact_key,
                    "value": val,
                    "count": len(group),
                    "entries": [{
                        "layer": g.get("layer"), "source": g.get("source"),
                        "priority": g.get("priority"), "chars": g.get("chars"),
                        "content_head": str(g.get("content", ""))[:100],
                    } for g in group],
                })

        # 2) 同轮极性矛盾（同一 key 既有 require 又有 forbid）
        control = [i for i in rec.get("injections", [])
                   if i.get("layer") == "control"]
        controls_total += len(control)
        polar: dict[str, dict[str, list[dict]]] = {}
        for inj in control:
            text = str(inj.get("content", ""))
            if _HARD_OUTCOME_RE.search(text):
                hard_outcomes.append({
                    "round": rec.get("round"), "source": inj.get("source"),
                    "priority": inj.get("priority"),
                    "content_head": text[:120],
                })
            if any(m in text for m in _KP_DISCRETION_MARKERS):
                discretion += 1
            for key in keys:
                pol = _instruction_polarity(text, key)
                if pol:
                    polar.setdefault(key, {}).setdefault(pol, []).append({
                        "source": inj.get("source"),
                        "content_head": text[:100],
                    })
        for key, ways in polar.items():
            if ways.get("require") and ways.get("forbid"):
                contradictions.append({
                    "round": rec.get("round"),
                    "kind": "tool_or_action_polarity",
                    "key": key,
                    "require": ways["require"][:3],
                    "forbid": ways["forbid"][:3],
                })

    # 3) 跨轮重复（同 source+同文本反复出现的控制层指令；提示性记录）
    ctrl_counts: Counter = Counter()
    ctrl_meta: dict[tuple, dict] = {}
    for rec in rounds:
        for inj in rec.get("injections", []):
            if inj.get("layer") != "control":
                continue
            k = (str(inj.get("source")), _norm(inj.get("content", "")))
            if not k[1]:
                continue
            ctrl_counts[k] += 1
            ctrl_meta.setdefault(k, {
                "source": inj.get("source"),
                "priority": inj.get("priority"),
                "chars": inj.get("chars"),
                "content_head": str(inj.get("content", ""))[:100],
            })
    persistent = []
    for k, n in sorted(ctrl_counts.items(), key=lambda kv: (-kv[1], str(kv[0]))):
        if n > 1:
            persistent.append({**ctrl_meta[k], "rounds_seen": n})
    return {
        "duplicates": duplicates,
        "duplicate_by_kind": dict(sorted(Counter(
            d.get("kind") for d in duplicates).items())),
        "persistent_control_repeats": persistent[:40],
        "contradictions": contradictions,
        "narrative_authority": {
            "hard_outcome_candidates": hard_outcomes,
            "hard_outcome_candidate_count": len(hard_outcomes),
            "kp_discretion_instruction_count": discretion,
            "control_instruction_total": controls_total,
            "note": "候选按正则机械扫描，只记录供人读；不等同裁决。",
        },
    }


# ============================================================
# 双臂执行
# ============================================================
def _character(engine) -> dict:
    stats = engine.rules.roll_stats()
    return {
        "name": "林远", "age": 27, "gender": "男",
        "bg": "来查访叔父死因的记者",
        "attributes": stats["attributes"],
        "skills": {**engine.rules.cfg["skills"]["defaults"],
                   "侦查": 50, "图书馆使用": 50, "心理学": 50, "聆听": 50},
    }


def _planned_enabled(arm: str, name: str) -> bool:
    default = bool(config.MODULE_DEFAULTS.get(name, True))
    if arm == "baseline_A":
        return default and name in CORE_A
    return default


def _trim_layer_chars(entries: list[dict], layer: str, budget: int) -> int:
    """复用 assembler._trim_layer 的字符口径（排序后按预算贪心，超预算截断）。"""
    used = 0
    for e in sorted(entries, key=lambda x: int(x.get("priority", 5))):
        c = str(e.get("content", ""))
        if used + len(c) <= budget:
            used += len(c)
        else:
            remain = budget - used
            if remain > 120:
                used = budget
            break
    return used


async def run_arm(arm: str) -> dict:
    print(f"\n-- 臂：{arm} --")
    random.seed(RANDOM_SEED)      # 两臂同起点（可复跑）
    with tempfile.TemporaryDirectory(prefix=f"coc-kp-{arm}-",
                                     ignore_cleanup_errors=True) as tmp:
        engine = build_coc_engine(
            llm=LLMClient(mock_backend=coc_mock.mock_stream,
                          error_hints=config.ERROR_HINTS),
            saves_dir=tmp,
        )
        for cls in MODULE_CLASSES:
            mod = cls()
            mod.default_enabled = _planned_enabled(arm, mod.name)
            engine.register_module(mod)
        if engine.get_module("module_config_parser") is not None:
            engine.get_module("module_config_parser").load_config()

        probe = RoundProbe(engine)      # new_game 阶段 active=False，不记入轮次
        sid = engine.new_game(_character(engine))
        rounds: list[dict] = []
        for idx in range(1, ROUNDS + 1):
            player_input = INPUTS[(idx - 1) % len(INPUTS)]
            probe.begin(idx, player_input)
            events: list[dict] = []
            exc_text = ""
            nar = ""
            try:
                async for ev in engine.process_round(sid, player_input):
                    events.append(ev)
                    t = ev.get("type")
                    if t == "delta":
                        nar += str(ev.get("text") or "")
                    elif t == "replace":
                        txt = ev.get("text")
                        if isinstance(txt, str):
                            nar = txt
            except Exception as exc:        # 未捕获异常：原文留档
                exc_text = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}"
            snap = probe.finish()

            done_count = 0
            error_msgs: list[str] = []
            round_end_info: dict = {}
            tool_events: list[dict] = []
            ev_counts: Counter = Counter()
            for ev in events:
                t = ev.get("type")
                ev_counts[str(t)] += 1
                if t == "done":
                    done_count += 1
                elif t == "error":
                    error_msgs.append(str(ev.get("message") or ""))
                elif t == "round_end":
                    round_end_info = {
                        "status": ev.get("status"),
                        "empty_output": ev.get("empty_output"),
                        "soft_failure": ev.get("soft_failure"),
                    }
                elif t == "tool":
                    tool_events.append({"name": ev.get("name"),
                                        "args": ev.get("args")})

            injections = snap["injections"]
            control = [i for i in injections if i.get("layer") == "control"]
            hidden_declared = [c for c in snap["constraints_added"]
                               if c.get("kind") == "hidden"]
            by_layer: dict[str, dict] = {}
            for inj in injections:
                layer = str(inj.get("layer"))
                slot = by_layer.setdefault(layer, {"count": 0, "chars": 0})
                slot["count"] += 1
                slot["chars"] += int(inj.get("chars") or 0)
            budget = int(config.CONTEXT_BUDGET.get("control", 2200))
            llm_with_tools = [c for c in snap["llm_calls"] if c.get("has_tools")]
            tool_choices = [c.get("tool_choice") for c in llm_with_tools
                            if c.get("tool_choice")]
            rec = {
                "round": idx,
                "input": player_input,
                "done": done_count > 0,
                "done_events": done_count,
                "error": "; ".join(error_msgs),
                "exception": exc_text,
                "event_counts": dict(ev_counts),
                "round_end": round_end_info,
                "narrative_chars": len(nar),
                "narrative_sample": nar[:100],
                # 隐藏指令（实际进控制层的 = 本轮消费的控制层注入）
                "hidden_count": len(control),
                "hidden_instructions": [{
                    "source": h.get("source"),
                    "priority": h.get("priority"),
                    "chars": h.get("chars"),
                    "content": h.get("content"),
                } for h in control],
                "hidden_sources": _count_by(control, "source"),
                "hidden_priorities": _count_by(control, "priority"),
                "hidden_chars_total": sum(int(h.get("chars") or 0)
                                          for h in control),
                "hidden_declared_count": len(hidden_declared),
                "hidden_declared": [{
                    "source": c.get("source"),
                    "priority": c.get("priority"),
                    "chars": c.get("chars"),
                    "content": c.get("content"),
                } for c in hidden_declared],
                # 注入上下文长度
                "injected_count": len(injections),
                "injected_chars_total": sum(int(i.get("chars") or 0)
                                            for i in injections),
                "injected_by_layer": by_layer,
                "injections": injections,
                "context": {
                    "control_effective_chars": _trim_layer_chars(
                        control, "control", budget),
                    "control_budget": budget,
                    "all_layer_budget": dict(config.CONTEXT_BUDGET),
                    "llm_calls_total": len(snap["llm_calls"]),
                    "llm_calls_with_tools": len(llm_with_tools),
                    "llm_context_chars_max": max(
                        [int(c.get("chars") or 0) for c in llm_with_tools] or [0]),
                    "llm_system_chars_max": max(
                        [int(c.get("system_chars") or 0) for c in llm_with_tools]
                        or [0]),
                    "assembled_chars_max": max(
                        [int(c.get("chars") or 0) for c in snap["assemble_calls"]]
                        or [0]),
                    "assembled_messages_max": max(
                        [int(c.get("messages") or 0) for c in snap["assemble_calls"]]
                        or [0]),
                },
                # 强制调用与工具事件
                "required_tools": [r["tool"] for r in snap["required"]],
                "taken_required_tools": [t["tool"] for t in snap["taken"]],
                "tool_choice_passed": tool_choices,
                "tool_calls": tool_events,
            }
            rounds.append(rec)
            print(f"  [round {idx:02d}] input={player_input!r} "
                  f"done={rec['done']} hidden={rec['hidden_count']} "
                  f"hidden_chars={rec['hidden_chars_total']} "
                  f"ctx={rec['context']['llm_context_chars_max']} "
                  f"forced={rec['tool_choice_passed']} "
                  f"errors={len(error_msgs)} exc={bool(exc_text)}")

        health = engine.bus.get_health_report()
        switches = engine.bus.export_switches()
        enabled = sorted(n for n, on in switches.items() if on)
        disabled = sorted(n for n, on in switches.items() if not on)
        return {
            "arm": arm,
            "enabled_modules": enabled,
            "disabled_modules": disabled,
            "module_count": len(switches),
            "sealed_enabled": sorted(n for n in SEALED if n in enabled),
            "health": {
                "unavailable": sorted(n for n, h in health.items()
                                      if not h.get("available")),
                "fail_counts": {n: int(h.get("fail_count") or 0)
                                for n, h in health.items()
                                if int(h.get("fail_count") or 0)},
            },
            "tool_names": sorted(t.get("name") for t in engine.gateway.list_tools()
                                 if isinstance(t, dict) and t.get("name")),
            "rounds": rounds,
        }


def _summarize(arm_result: dict) -> dict:
    rounds = arm_result["rounds"]
    n = len(rounds)
    hidden_total = sum(r["hidden_count"] for r in rounds)
    hidden_sources: Counter = Counter()
    hidden_priorities: Counter = Counter()
    for r in rounds:
        hidden_sources.update(r["hidden_sources"])
        hidden_priorities.update(r["hidden_priorities"])
    ctx = [r["context"]["llm_context_chars_max"] for r in rounds]
    hidden_chars = [r["hidden_chars_total"] for r in rounds]
    forced_required = [t for r in rounds for t in r["required_tools"]]
    forced_taken = [t for r in rounds for t in r["taken_required_tools"]]
    forced_choices = [t for r in rounds for t in r["tool_choice_passed"]]
    return {
        "rounds": n,
        "done": sum(1 for r in rounds if r["done"]),
        "errors": sum(1 for r in rounds if r["error"]),
        "exceptions": sum(1 for r in rounds if r["exception"]),
        "hidden_total": hidden_total,
        "hidden_per_round_avg": round(hidden_total / n, 3) if n else 0,
        "hidden_per_round_max": max([r["hidden_count"] for r in rounds] or [0]),
        "hidden_chars_total": sum(hidden_chars),
        "hidden_chars_per_round_avg": round(sum(hidden_chars) / n, 1) if n else 0,
        "hidden_chars_per_round_max": max(hidden_chars or [0]),
        "hidden_sources": dict(sorted(hidden_sources.items())),
        "hidden_priorities": dict(sorted(hidden_priorities.items())),
        "llm_context_chars_max": max(ctx or [0]),
        "llm_context_chars_avg": round(sum(ctx) / n, 1) if n else 0,
        "required_tools": sorted(set(forced_required)),
        "required_tool_declarations": len(forced_required),
        "required_tool_taken": len(forced_taken),
        "tool_choice_passed": sorted(set(forced_choices)),
        "tool_choice_calls": len(forced_choices),
        "tool_calls": sorted({t["name"] for r in rounds for t in r["tool_calls"]}),
        "control_effective_chars_max": max(
            [r["context"]["control_effective_chars"] for r in rounds] or [0]),
    }


async def main() -> int:
    print("核心22 KP叙事对照（baseline_A vs reference_core22；10 输入 × 2 臂；Mock 离线）：")
    tree_before = _tree_runtime_files()
    payload: dict = {
        "test": "core22-kp-compare",
        "date": "2026-01-01",
        "inputs": list(INPUTS),
        "rounds": ROUNDS,
        "groups": {"A": list(CORE_A), "B": list(CORE_B), "C": list(CORE_C),
                   "sealed": list(SEALED)},
        "expected_forced": list(EXPECTED_FORCED),
        "defaults": {k: bool(v) for k, v in config.MODULE_DEFAULTS.items()},
        "feature_env_cleared": list(_ENV_SWITCHES),
    }

    # ---- 配置口径（不简单全 True）----
    defaults = config.MODULE_DEFAULTS
    on_default = sorted(k for k, v in defaults.items() if v)
    off_default = sorted(k for k, v in defaults.items() if not v)
    check("KP01 config.MODULE_DEFAULTS 26 个：22 核心默认开 / 4 封存默认关",
          len(defaults) == 26 and set(on_default) == set(CORE22)
          and set(off_default) == set(SEALED),
          f"on={on_default} off={off_default}")

    arms: dict[str, dict] = {}
    for arm in ("baseline_A", "reference_core22"):
        arms[arm] = await run_arm(arm)

    # ---- 臂配置检查 ----
    base = arms["baseline_A"]
    ref = arms["reference_core22"]
    # 由 assembly 装配。三者都不属于 MODULE_CLASSES 的计划表；两臂都多这三个模块，
    # 计数 26 → 29。
    scene_graph = "scene_graph"
    recall_contract = "recall_contract"
    location_authority = "location_authority"
    check("KP02 基线臂只启用 A 组 11 个 + 装配模块 scene_graph + recall_contract"
          " + location_authority（B/C 关、4 封存关）",
          base["enabled_modules"] == sorted(set(CORE_A) | {scene_graph, recall_contract, location_authority})
          and base["module_count"] == 29 and not base["sealed_enabled"],
          brief({"enabled": base["enabled_modules"],
                 "disabled": base["disabled_modules"]}))
    check("KP03 参考臂启用核心 22（A+B+C）+ 装配模块 scene_graph + recall_contract"
          " + location_authority，4 封存仍关",
          ref["enabled_modules"] == sorted(set(CORE22) | {scene_graph, recall_contract, location_authority})
          and ref["module_count"] == 29 and not ref["sealed_enabled"],
          brief({"enabled": ref["enabled_modules"],
                 "disabled": ref["disabled_modules"]}))
    check("KP04 B 组每个模块都有开/关样本（基线关 / 参考开）",
          all((m in ref["enabled_modules"]) and
              (m in base["disabled_modules"]) for m in CORE_B),
          brief({"B": list(CORE_B),
                 "base_enabled_B": [m for m in CORE_B if m in base["enabled_modules"]],
                 "ref_enabled_B": [m for m in CORE_B if m in ref["enabled_modules"]]}))

    # ---- 轮次完成/异常 ----
    for arm_name, arm in (("基线臂", base), ("参考臂", ref)):
        rounds = arm["rounds"]
        done_ok = all(r["done"] and r["done_events"] == 1 and not r["error"]
                      and not r["exception"] for r in rounds)
        bad = [{"round": r["round"], "done": r["done"],
                "done_events": r["done_events"], "error": r["error"],
                "exception": r["exception"][:400]}
               for r in rounds if not (r["done"] and r["done_events"] == 1
                                       and not r["error"] and not r["exception"])]
        check(f"KP05 {arm_name} 10/10 轮 done、每轮恰 1 条 done、无 error/未捕获异常",
              len(rounds) == ROUNDS and done_ok,
              brief(bad or [{"rounds": len(rounds)}]))
        check(f"KP06 {arm_name} 每轮记录字段齐全（隐藏指令/上下文/强制/异常/完成）",
              all(all(k in r for k in (
                  "hidden_count", "hidden_sources", "hidden_priorities",
                  "hidden_chars_total", "hidden_instructions",
                  "injected_chars_total", "injected_by_layer", "context",
                  "required_tools", "taken_required_tools", "tool_choice_passed",
                  "error", "exception", "done"))
                  and all(k in r["context"] for k in (
                      "control_effective_chars", "llm_context_chars_max",
                      "llm_system_chars_max", "assembled_chars_max"))
                  for r in rounds),
              brief([r["round"] for r in rounds]))
        check(f"KP07 {arm_name} 控制层注入不超硬上限（<= CONTEXT_BUDGET.control）",
              all(r["context"]["control_effective_chars"]
                  <= r["context"]["control_budget"] for r in rounds),
              brief([{"round": r["round"],
                      "eff": r["context"]["control_effective_chars"],
                      "budget": r["context"]["control_budget"]}
                     for r in rounds]))

    # ---- 强制调用 ----
    for arm_name, arm in (("基线臂", base), ("参考臂", ref)):
        all_forced = sorted({
            t for r in arm["rounds"]
            for t in ([*r["required_tools"], *r["taken_required_tools"],
                       *r["tool_choice_passed"]])
        })
        check(f"KP08 {arm_name} 无未预期强制调用（仅 {list(EXPECTED_FORCED)}）",
              set(all_forced) <= set(EXPECTED_FORCED),
              brief(all_forced))
        year_round = arm["rounds"][4]      # 固定输入第 5 条 = 年份/季节问句
        check(f"KP09 {arm_name} 年份/季节问句轮不再强制已退出调用面的工具",
              not year_round["required_tools"]
              and not year_round["taken_required_tools"]
              and not year_round["tool_choice_passed"],
              brief({"required": year_round["required_tools"],
                     "taken": year_round["taken_required_tools"],
                     "tool_choice": year_round["tool_choice_passed"]}))
    forced_sets = []
    for arm in (base, ref):
        forced_sets.append(sorted({
            t for r in arm["rounds"]
            for t in ([*r["required_tools"], *r["taken_required_tools"],
                       *r["tool_choice_passed"]])
        }))
    check("KP10 两臂强制调用集合一致（B/C 未新增强制工具）",
          forced_sets[0] == forced_sets[1], brief(forced_sets))

    # ---- 模块健康（异常）----
    for arm_name, arm in (("基线臂", base), ("参考臂", ref)):
        h = arm["health"]
        check(f"KP11 {arm_name} 无模块熔断/失败计数",
              not h["unavailable"] and not h["fail_counts"],
              brief(h))

    # ---- 重复 / 矛盾 / 叙事裁决候选（只记录，不按此判失败）----
    scans = {}
    for arm_name, arm in (("baseline_A", base), ("reference_core22", ref)):
        scans[arm_name] = scan_rounds(arm["rounds"], arm["tool_names"])
    check("KP12 重复注入/明显矛盾/叙事裁决扫描已执行并产出结构",
          all(isinstance(s["duplicates"], list)
              and isinstance(s.get("duplicate_by_kind"), dict)
              and isinstance(s["persistent_control_repeats"], list)
              and isinstance(s["contradictions"], list)
              and isinstance(s["narrative_authority"], dict)
              for s in scans.values()),
          brief({k: {"dup": len(v["duplicates"]),
                     "contra": len(v["contradictions"]),
                     "hard": v["narrative_authority"]["hard_outcome_candidate_count"]}
                 for k, v in scans.items()}))

    # ---- 同轮/同事实重复=0（两臂；保留上面完整记录结构，仅加验收断言）----
    dup_scan = {
        k: {"duplicate_by_kind": v["duplicate_by_kind"],
            "duplicates": v["duplicates"]}
        for k, v in scans.items()
    }
    check("KP12A 两臂同轮重复/同事实重复=0",
          all(v["duplicate_by_kind"].get("same_round_duplicate", 0) == 0
              and v["duplicate_by_kind"].get("same_fact_duplicate", 0) == 0
              for v in scans.values()),
          brief(dup_scan))

    # ---- 后续轮提示仍保留（去重只作用于同轮，后续轮 p2/p4 不回退）----
    def _hidden_rounds(arm_result: dict, source: str, priority: int) -> list[int]:
        return [r["round"] for r in arm_result["rounds"]
                if r["round"] > 1
                and any(h.get("source") == source
                        and h.get("priority") == priority
                        for h in r["hidden_instructions"])]

    later = {
        "baseline_A|module_config_parser|p2":
            _hidden_rounds(base, "module_config_parser", 2),
        "reference_core22|module_config_parser|p2":
            _hidden_rounds(ref, "module_config_parser", 2),
        "reference_core22|theme_consistency|p4":
            _hidden_rounds(ref, "theme_consistency", 4),
        "reference_core22|chaos_seed|p4":
            _hidden_rounds(ref, "chaos_seed", 4),
    }
    check("KP12B 后续轮 p2/p4 仍注入（基调浮动/氛围间隔/混沌倾向）",
          all(later.values()),
          brief(later))

    # ---- 对照摘要 ----
    summary = {name: _summarize(arm) for name, arm in arms.items()}
    compare = {
        "hidden_total_delta": summary["reference_core22"]["hidden_total"]
        - summary["baseline_A"]["hidden_total"],
        "hidden_per_round_max_delta":
            summary["reference_core22"]["hidden_per_round_max"]
            - summary["baseline_A"]["hidden_per_round_max"],
        "hidden_chars_total_delta":
            summary["reference_core22"]["hidden_chars_total"]
            - summary["baseline_A"]["hidden_chars_total"],
        "llm_context_chars_max_delta":
            summary["reference_core22"]["llm_context_chars_max"]
            - summary["baseline_A"]["llm_context_chars_max"],
        "duplicates_delta":
            len(scans["reference_core22"]["duplicates"])
            - len(scans["baseline_A"]["duplicates"]),
        "contradictions_delta":
            len(scans["reference_core22"]["contradictions"])
            - len(scans["baseline_A"]["contradictions"]),
        "hard_outcome_candidates_delta":
            scans["reference_core22"]["narrative_authority"]["hard_outcome_candidate_count"]
            - scans["baseline_A"]["narrative_authority"]["hard_outcome_candidate_count"],
    }

    # 序列化前裁掉 static 提示词全文（保留长度；避免 JSON 无谓膨胀）
    for arm in arms.values():
        for rec in arm["rounds"]:
            rec["injections"] = [{
                **{k: v for k, v in inj.items() if k != "content"},
                "content": (str(inj.get("content", ""))[:200]
                            if inj.get("layer") == "static" else
                            inj.get("content")),
            } for inj in rec.get("injections", [])]

    tree_after = _tree_runtime_files()
    artifacts_ok = (tree_before[0] == tree_after[0]
                    and tree_before[1] == tree_after[1]
                    and tree_before[2] == tree_after[2])
    check("KP13 测试运行未在目标树新增 logs/saves/pyc",
          artifacts_ok,
          brief({"before": tree_before, "after": tree_after}))

    payload.update({
        "arms": {name: {k: v for k, v in arm.items() if k != "rounds"}
                 for name, arm in arms.items()},
        "round_records": {name: arm["rounds"] for name, arm in arms.items()},
        "summary": summary,
        "compare": compare,
        "scan": scans,
        "runtime_artifacts_before": tree_before,
        "runtime_artifacts_after": tree_after,
        "checks": [{"name": n, "ok": ok, "detail": d}
                   for n, ok, d in RESULTS],
    })

    print("\n=== 对照摘要 ===")
    print(json.dumps({"summary": summary, "compare": compare,
                      "scan_counts": {
                          k: {"duplicates": len(v["duplicates"]),
                              "duplicate_by_kind": v["duplicate_by_kind"],
                              "persistent_repeats": len(v["persistent_control_repeats"]),
                              "contradictions": len(v["contradictions"]),
                              "hard_outcome_candidates":
                                  v["narrative_authority"]["hard_outcome_candidate_count"],
                              "kp_discretion_instructions":
                                  v["narrative_authority"]["kp_discretion_instruction_count"]}
                          for k, v in scans.items()}},
                     ensure_ascii=False, indent=2, default=str))

    print("\n=== KP-COMPARE-JSON-BEGIN ===")
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    print("=== KP-COMPARE-JSON-END ===")

    # 重复/矛盾只记录，不作为失败；硬检查（完成/异常/强制/配置/工件）才决定退出码。
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"\n结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
