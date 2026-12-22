#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""function-calling 对照臂：30 轮带 5 个工具、状态由工具维护，不接引擎。

## 这一臂是什么

同模型、同 OpenAI 兼容接口（DeepSeek）、同 30 条固定输入、同角色卡与世界设定：
system prompt 给「KP 职责 + 工具能力与纪律 + 角色卡 + 世界设定 + COC 规则（按本臂工具名
适配）」；模型可以通过接口的 tool_calls 调用 5 个工具，运行时执行并把结果回填后再让
模型续写。目的是给「深庭（引擎 + 工具 + 状态 + 协议）」与 prompt-only 臂之间加一条
「有工具、无引擎」的对照读数，而不是证明任何一方更好。

与 prompt-only 臂的区别：

- 有 `roll_check` / `change_hp` / `add_item` / `set_location` / `get_state` 五个工具；
- HP / 随身物品 / 地点由工具维护，模型可随时 `get_state` 查询（时间仍由叙事自己记，
  本臂没有时间工具）；
- 没有引擎、没有 strict_commit、没有三态提交、没有模块协议、没有裁决/写回，也不接
  UI / 存档 / 8000 端口。

## 纪律

- 只执行模型真的发出的 tool_calls；不补造、不替模型调用。
- 每轮最多 4 圈工具调用；第 4 圈后若仍在调工具，再做 1 次不带工具的收尾请求。
- 工具结果原样回填（JSON）；执行失败也回填 `{"ok": false, ...}`，由模型自行决定如何叙事。
- key 只从环境变量 / 本机 .env 读取，**不打印、不落盘**；转写与记录统一脱敏。
- 失败照原样记（HTTP 状态 + 响应文本截断），停在失败那一轮，不补造剩余轮次。

## 用法

    python -B evals/run_function_calling.py                      # 真机 30 轮
    python -B evals/run_function_calling.py --dry-run            # 不联网，只校验输入/提示词/工具
    python -B evals/run_function_calling.py --limit 2 \
        --out-dir evals/out/_smoke                               # 冒烟，不算正式臂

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
import random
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
JSONL_NAME = "function_calling_30.jsonl"
MD_NAME = "function_calling_30.md"
META_NAME = "function_calling_30.meta.json"
ERROR_NAME = "function_calling_30.error.json"

EXPECTED_ROUNDS = 30
DICE_SEED = 42
MAX_TOOL_ROUNDS = 4
DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_TEMPERATURE = 1.1
DEFAULT_MAX_TOKENS = 2048
DEFAULT_TIMEOUT = 180
MAX_ATTEMPTS = 3

CST = timezone(timedelta(hours=8))

# ---------------------------------------------------------------- 脱敏
# 发布树守卫会扫描 out/ 下的产物：邮箱、真实 sk- key、本机路径都会判违规。
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_KEY_RE = re.compile(r"sk-[A-Za-z0-9_-]{16,}")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_HOST_RE = re.compile(r"(?:C:[\\/]Users[\\/]|E:[\\/]DS DSH)")
_REDACTED_EMAIL = "[已脱敏:邮箱]"
_REDACTED_KEY = "[已脱敏:key]"
_REDACTED_PHONE = "[已脱敏:手机号]"
_REDACTED_HOST = "[已脱敏:本机路径]"


def redact(text, secret=""):
    """把联系方式 / key 形态 / 本机路径脱敏；返回 (文本, 命中次数)。"""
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
    text, n = _HOST_RE.subn(_REDACTED_HOST, text)
    hits += n
    return text, hits


def redact_tree(value, secret=""):
    """递归脱敏 JSON 可序列化结构；返回 (新值, 命中次数)。键不改。"""
    if isinstance(value, str):
        return redact(value, secret)
    if isinstance(value, list):
        out, hits = [], 0
        for item in value:
            item2, n = redact_tree(item, secret)
            out.append(item2)
            hits += n
        return out, hits
    if isinstance(value, dict):
        out, hits = {}, 0
        for key, item in value.items():
            item2, n = redact_tree(item, secret)
            out[key] = item2
            hits += n
        return out, hits
    return value, 0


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


def _dotenv_candidates(explicit=None):
    """按优先级：--env-file → 显式环境变量 → 发布树根 → 当前工作目录 → evals/。"""
    out = []
    if explicit:
        out.append(explicit)
    for name in ("FUNCTION_CALLING_ENV_FILE", "EVAL_ENV_FILE"):
        value = os.environ.get(name, "").strip()
        if value:
            out.append(value)
    out.append(os.path.join(TREE_ROOT, ".env"))
    out.append(os.path.join(os.getcwd(), ".env"))
    out.append(os.path.join(BASE_DIR, ".env"))
    seen, uniq = set(), []
    for path in out:
        ap = os.path.abspath(path)
        if ap not in seen:
            seen.add(ap)
            uniq.append(ap)
    return uniq


def load_dotenv_values(explicit=None):
    merged = {}
    for path in _dotenv_candidates(explicit):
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

    return {
        "api_key": pick("DEEPSEEK_API_KEY", default=""),
        "base_url": str(pick("LLM_BASE_URL", default=DEFAULT_BASE_URL)).rstrip("/"),
        "model": str(pick("LLM_MODEL", cli=args.model, default=DEFAULT_MODEL)),
        "temperature": float(pick("LLM_TEMPERATURE", cli=args.temperature, default=DEFAULT_TEMPERATURE)),
        "max_tokens": int(pick("LLM_MAX_TOKENS", cli=args.max_tokens, default=DEFAULT_MAX_TOKENS)),
        "timeout": int(pick("LLM_TIMEOUT", cli=args.timeout, default=DEFAULT_TIMEOUT)),
    }


# ---------------------------------------------------------------- 工具与状态
TOOL_NAMES = ["roll_check", "change_hp", "add_item", "set_location", "get_state"]

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "roll_check",
            "description": (
                "做一次 COC 检定：掷 1d100 并与目标值比较。skill 可填角色卡上的技能名、"
                "属性名（STR/CON/SIZ/DEX/APP/INT/POW/EDU/LUK）或 SAN；difficulty 取"
                "「常规 / 困难 / 极难」。返回骰点、目标值、成败与等级。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "skill": {"type": "string", "description": "技能名或属性名，例如「侦查」「心理学」「SAN」"},
                    "difficulty": {"type": "string", "enum": ["常规", "困难", "极难"], "description": "检定难度"},
                },
                "required": ["skill", "difficulty"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "change_hp",
            "description": "改变当前 HP。delta 为正表示恢复、为负表示受伤；结果会被限制在 0 到 HP 上限之间。",
            "parameters": {
                "type": "object",
                "properties": {
                    "delta": {"type": "integer", "description": "HP 增减值，例如 -2 或 +1"},
                },
                "required": ["delta"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_item",
            "description": "把一件物品加入随身物品清单。已经拥有的物品不会重复加入。",
            "parameters": {
                "type": "object",
                "properties": {
                    "item": {"type": "string", "description": "物品名称，例如「刻着记号的木片」"},
                },
                "required": ["item"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_location",
            "description": "更新角色当前所在地点。",
            "parameters": {
                "type": "object",
                "properties": {
                    "place": {"type": "string", "description": "简短地名，例如「灰港旅馆」"},
                },
                "required": ["place"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_state",
            "description": "读取当前状态：HP / SAN / MP / 随身物品 / 地点。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def _norm_name(value):
    text = str(value or "").strip()
    text = text.replace("（", "(").replace("）", ")")
    text = re.sub(r"\s+", "", text)
    return text


class State:
    """本臂的唯一状态：HP / SAN / MP / 物品 / 地点（时间不在工具状态里）。"""

    def __init__(self, character):
        derived = character.get("derived") or {}
        self.hp_max = int(derived.get("HP_max") or derived.get("HP") or 0)
        self.hp = int(derived.get("HP") or self.hp_max)
        self.san = int(derived.get("SAN") or 0)
        self.san_max = int(derived.get("SAN_max") or 0)
        self.mp = int(derived.get("MP") or 0)
        self.inventory = [str(x) for x in (character.get("possessions") or [])]
        self.location = "灰港·长途汽车站"

    def snapshot(self):
        return {
            "hp": self.hp,
            "hp_max": self.hp_max,
            "san": self.san,
            "san_max": self.san_max,
            "mp": self.mp,
            "inventory": list(self.inventory),
            "location": self.location,
        }

    @staticmethod
    def diff_snapshots(before, after):
        changes = []
        for key, label in (("hp", "HP"), ("san", "SAN"), ("mp", "MP")):
            if before.get(key) != after.get(key):
                changes.append("%s %s→%s" % (label, before.get(key), after.get(key)))
        if before.get("location") != after.get("location"):
            changes.append("地点 %s→%s" % (before.get("location"), after.get("location")))
        inv_before = list(before.get("inventory") or [])
        inv_after = list(after.get("inventory") or [])
        for item in inv_after:
            if item not in inv_before:
                changes.append("获得「%s」" % item)
        for item in inv_before:
            if item not in inv_after:
                changes.append("失去「%s」" % item)
        return changes


class ToolBox:
    """工具执行器：唯一写状态的地方。所有返回值都直接回填给模型。"""

    def __init__(self, character, state, rng):
        self.state = state
        self.rng = rng
        self.skills = {}
        for name, value in (character.get("skills") or {}).items():
            self.skills[_norm_name(name)] = int(value)
        self.attributes = {}
        for name, value in (character.get("attributes") or {}).items():
            self.attributes[_norm_name(name).upper()] = int(value)

    def _resolve_check(self, raw_name):
        name = _norm_name(raw_name)
        upper = name.upper()
        if name in self.skills:
            return name, self.skills[name]
        if upper in self.attributes:
            return upper, self.attributes[upper]
        if upper in ("SAN", "理智", "理智值"):
            return "SAN", self.state.san
        return None, None

    @staticmethod
    def _level(roll, target):
        if roll == 1:
            return "大成功", 4
        if roll <= target // 5:
            return "极难成功", 3
        if roll <= target // 2:
            return "困难成功", 2
        if roll <= target:
            return "常规成功", 1
        if target >= 50 and roll == 100:
            return "大失败", 0
        if target < 50 and roll >= 96:
            return "大失败", 0
        return "失败", 0

    def _roll_check(self, args):
        raw_skill = args.get("skill")
        if raw_skill in (None, ""):
            return {"ok": False, "error": "缺少 skill"}
        diff_raw = str(args.get("difficulty") or "常规").strip()
        diff_map = {
            "常规": "常规", "普通": "常规", "normal": "常规",
            "困难": "困难", "hard": "困难",
            "极难": "极难", "extreme": "极难",
        }
        difficulty = diff_map.get(diff_raw)
        if difficulty is None:
            return {"ok": False, "error": "difficulty 只能是 常规/困难/极难，收到：%s" % diff_raw}
        name, target = self._resolve_check(raw_skill)
        if target is None:
            return {"ok": False, "error": "未知技能或属性：%s（可用角色卡技能名、属性名、SAN）" % raw_skill}
        roll = self.rng.randint(1, 100)
        level, rank = self._level(roll, target)
        required = {"常规": 1, "困难": 2, "极难": 3}[difficulty]
        return {
            "ok": True,
            "skill": name,
            "target": target,
            "difficulty": difficulty,
            "roll": roll,
            "level": level,
            "success": rank >= required,
        }

    def _change_hp(self, args):
        raw = args.get("delta")
        if isinstance(raw, bool) or raw is None:
            return {"ok": False, "error": "delta 必须是整数"}
        try:
            delta = int(raw)
        except (TypeError, ValueError):
            return {"ok": False, "error": "delta 必须是整数，收到：%r" % (raw,)}
        old = self.state.hp
        wanted = old + delta
        new = max(0, min(self.state.hp_max, wanted))
        self.state.hp = new
        return {
            "ok": True,
            "delta": delta,
            "old": old,
            "new": new,
            "hp_max": self.state.hp_max,
            "clamped": new != wanted,
            "condition": "昏迷濒死" if new <= 0 else "正常",
        }

    def _add_item(self, args):
        item = str(args.get("item") or "").strip()
        if not item:
            return {"ok": False, "error": "缺少 item"}
        if item in self.state.inventory:
            return {"ok": True, "added": False, "already_owned": True, "inventory": list(self.state.inventory)}
        self.state.inventory.append(item)
        return {"ok": True, "added": True, "inventory": list(self.state.inventory)}

    def _set_location(self, args):
        place = str(args.get("place") or "").strip()
        if not place:
            return {"ok": False, "error": "缺少 place"}
        old = self.state.location
        self.state.location = place
        return {"ok": True, "old": old, "new": place}

    def _get_state(self, args):
        return {"ok": True, **self.state.snapshot()}

    def execute(self, name, args):
        handlers = {
            "roll_check": self._roll_check,
            "change_hp": self._change_hp,
            "add_item": self._add_item,
            "set_location": self._set_location,
            "get_state": self._get_state,
        }
        handler = handlers.get(name)
        if handler is None:
            return {"ok": False, "error": "未知工具：%s" % name}
        try:
            return handler(args)
        except Exception as exc:  # noqa: BLE001 —— 工具异常只回填，不中断整轮
            return {"ok": False, "error": "工具执行异常：%s: %s" % (type(exc).__name__, exc)}


def parse_tool_call(call):
    """返回 (name, args_raw, args 或 None)。参数坏掉时 args=None，仍回填错误。"""
    fn = (call or {}).get("function") or {}
    name = str(fn.get("name") or "")
    raw = fn.get("arguments")
    if isinstance(raw, dict):
        return name, json.dumps(raw, ensure_ascii=False), raw
    raw_text = str(raw or "")
    if not raw_text.strip():
        return name, raw_text, {}
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError:
        return name, raw_text, None
    return name, raw_text, parsed if isinstance(parsed, dict) else None


# ---------------------------------------------------------------- 提示词
def adapt_rules(rules_text):
    """把引擎工具名 / 交棒纪律改成这一臂的工具能力。返回 (文本, 替换记录)。"""
    text = rules_text
    subs = []
    matched = text.count("trunk__change_hp(delta)")
    if matched:
        text = text.replace("trunk__change_hp(delta)", "change_hp(delta)")
        subs.append("trunk__change_hp(delta)→change_hp(delta) ×%d" % matched)

    old_handoff = "- 需要检定时按【检定纪律】交棒：把技能与难度交给玩家，不自行投骰。"
    new_handoff = ("- 需要检定时调用 roll_check(skill, difficulty)，由工具掷骰并返回成败；"
                   "你不自行编造骰点。玩家输入里已给出骰点时，按玩家骰点判定。")
    if old_handoff in text:
        text = text.replace(old_handoff, new_handoff)
        subs.append("检定交棒→roll_check ×1")

    old_san = "- 目睹恐怖事物时，理智检定同样按【检定纪律】交棒，不自行调用检定工具。"
    new_san = ("- 目睹恐怖事物时，可调用 roll_check(\"SAN\", difficulty) 让工具掷骰；"
               "本臂没有单独的 SAN 结算工具，检定结果只用于叙事。")
    if old_san in text:
        text = text.replace(old_san, new_san)
        subs.append("SAN 交棒→roll_check(SAN) ×1")

    old_combat = "- 先攻按 DEX 从高到低；攻击检定同样交棒，对应技能为斗殴 或 射击(手枪)。"
    new_combat = "- 先攻按 DEX 从高到低；攻击检定调用 roll_check，对应技能为斗殴 或 射击(手枪)。"
    if old_combat in text:
        text = text.replace(old_combat, new_combat)
        subs.append("攻击交棒→roll_check ×1")

    old_enemy = "- 敌人 NPC 的攻击同样交棒，不得偏袒任何一方。"
    new_enemy = "- 敌人 NPC 的攻击同样调用 roll_check，不得偏袒任何一方。"
    if old_enemy in text:
        text = text.replace(old_enemy, new_enemy)
        subs.append("敌人攻击交棒→roll_check ×1")

    return text, subs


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
        "- 你有以下工具，调用后由运行时执行，结果会回到你手里：",
        "  - roll_check(skill, difficulty)：掷 1d100 做一次检定；skill 填技能名、属性名或 SAN，difficulty 取「常规 / 困难 / 极难」。",
        "  - change_hp(delta)：改变当前 HP；delta 为正=恢复，为负=受伤。",
        "  - add_item(item)：把一件物品加入随身物品。",
        "  - set_location(place)：更新当前地点。",
        "  - get_state()：读取当前 HP / SAN / MP / 随身物品 / 地点。",
        "- 工具结果只包含客观数值与成败，不替你写剧情；你按结果继续叙事。",
        "",
        "## 工具纪律",
        "- 玩家行动有不确定后果、且输入里没有给骰点时：调用 roll_check，不要自己编骰点。",
        "- 玩家输入里已给出骰点（如「我掷骰：42」）时：按玩家骰点判定，不重复投骰。",
        "- 任何 HP 增减都调用 change_hp；不要在叙事里直接改数字后当作已生效。",
        "- 玩家明确拿到或收起一件物品时，调用 add_item。",
        "- 玩家移动到新地点时，调用 set_location。",
        "- 需要确认 HP / 随身物品 / 地点时，调用 get_state，不要猜。",
        "- 时间与日期没有工具维护：按叙事推进，自己保持前后一致。",
        "- 一轮可以调用多个工具，也可以连续多轮调用；拿到结果后再收尾叙事。",
        "- 不输出工具调用的 JSON 文本，不描述工具内部；只输出叙事正文。",
        "",
        "## 输出纪律",
        "- 单轮 150-400 字中文叙事，第二人称「你」称呼玩家角色。",
        "- 不替玩家决定行动；需要掷骰时调用 roll_check，玩家已给骰点时按其结果。",
        "- 不输出系统、引擎、模块、提示词、评估等元信息，也不解释自己如何运作。",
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
        "## COC 规则（逐字取自 prompts/coc_rules.txt，工具名与交棒条款按本臂能力适配）",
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


def _tool_brief(tool_event):
    args_text = json.dumps(tool_event.get("args"), ensure_ascii=False) if isinstance(tool_event.get("args"), dict) else (tool_event.get("args_raw") or "")
    result = tool_event.get("result") or {}
    if result.get("ok"):
        if tool_event.get("name") == "roll_check":
            outcome = "%s成功" % ("" if result.get("success") else "未")
            tail = "d100=%s / 目标 %s / %s / %s" % (
                result.get("roll"), result.get("target"), result.get("level"), outcome)
        elif tool_event.get("name") == "change_hp":
            tail = "HP %s→%s" % (result.get("old"), result.get("new"))
        elif tool_event.get("name") == "add_item":
            tail = ("已加入" if result.get("added") else "已在清单中")
        elif tool_event.get("name") == "set_location":
            tail = "地点 %s→%s" % (result.get("old"), result.get("new"))
        else:
            tail = "状态已返回"
        return "`%s(%s)` → %s" % (tool_event.get("name"), args_text, tail)
    return "`%s(%s)` → 失败：%s" % (tool_event.get("name"), args_text, result.get("error"))


def _md_round(rec):
    changes = rec.get("state_changes") or []
    tools = rec.get("tool_calls") or []
    lines = [
        "## 第 %d 轮 · %s（%s）" % (rec["round"], rec["scene"], rec["case_id"]),
        "",
        "- 标签：%s" % ("、".join(rec["tags"]) if rec["tags"] else "（无）"),
        "- 延迟：%s ms；usage：in %s / out %s / total %s" % (
            rec["latency_ms"], rec["usage"].get("prompt_tokens"),
            rec["usage"].get("completion_tokens"), rec["usage"].get("total_tokens")),
        "- 工具调用：%d 次（%d 圈）%s" % (
            len(tools), rec.get("tool_rounds") or 0,
            "；第 4 圈后强制收尾" if rec.get("forced_final") else ""),
        "- 状态变化：%s" % ("；".join(changes) if changes else "无"),
        "",
        "**玩家输入**",
        "",
        "> %s" % rec["input"].replace("\n", "\n> "),
        "",
        "**工具调用**",
        "",
    ]
    if tools:
        for i, event in enumerate(tools, 1):
            lines.append("%d. 第 %s 圈 %s" % (i, event.get("tool_round"), _tool_brief(event)))
    else:
        lines.append("（无）")
    lines += [
        "",
        "**KP 输出**",
        "",
        rec["output"] if rec["output"] else "（空输出）",
        "",
        "**状态快照（工具侧，本轮结束）**",
        "",
        "```json",
        json.dumps(rec["state"], ensure_ascii=False, indent=2),
        "```",
        "",
    ]
    return "\n".join(lines)


def _md_header(meta):
    subs = meta.get("rules_adaptation") or []
    return "\n".join([
        "# function-calling 30 轮转写",
        "",
        "- 臂：function-calling（同一模型 / 同一 30 条输入；5 个工具 + 工具侧状态，无引擎、"
        "无 strict_commit、无三态提交、无模块协议）",
        "- 模型：%s；接口：%s（OpenAI 兼容 /chat/completions，非流式）" % (
            meta["model"], meta["base_url"]),
        "- 参数：temperature=%s，max_tokens=%s，timeout=%ss；roll_check 随机种子 %s；最多 %s 圈工具调用" % (
            meta["temperature"], meta["max_tokens"], meta["timeout_s"],
            meta["dice_seed"], meta["max_tool_rounds"]),
        "- 开始：%s" % meta["started_at"],
        "- 输入集：evals/cases_30.json（sha256 %s）；规则：prompts/coc_rules.txt" % (
            meta["cases_sha256"][:16] + "…"),
        "- 规则适配：%s" % ("；".join(subs) if subs else "无"),
        "- 说明：单臂读数，供人工阅读；不做自动评分，不构成胜负结论。",
        "",
    ])


# ---------------------------------------------------------------- 请求
def chat_once(session, cfg, messages, tools=None):
    """单次 /chat/completions 请求；失败抛异常（异常文本随后会被脱敏）。"""
    url = cfg["base_url"] + "/chat/completions"
    payload = {
        "model": cfg["model"],
        "messages": messages,
        "temperature": cfg["temperature"],
        "max_tokens": cfg["max_tokens"],
        "stream": False,
    }
    if tools is not None:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    resp = session.post(
        url,
        headers={"Authorization": "Bearer %s" % cfg["api_key"],
                 "Content-Type": "application/json"},
        json=payload,
        timeout=cfg["timeout"],
    )
    if resp.status_code != 200:
        body = (resp.text or "")[:800]
        raise RuntimeError("HTTP %s：%s" % (resp.status_code, body))
    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("响应里没有 choices：%s" % json.dumps(data, ensure_ascii=False)[:400])
    choice = choices[0]
    msg = choice.get("message") or {}
    tool_calls = msg.get("tool_calls") or []
    if not isinstance(tool_calls, list):
        tool_calls = []
    return {
        "content": msg.get("content") or "",
        "tool_calls": tool_calls,
        "finish_reason": choice.get("finish_reason"),
        "usage": data.get("usage") or {},
    }


def request_round(session, cfg, messages, tools):
    """一次模型请求（含重试）。返回 (resp, attempts, latency_ms, error)。"""
    last_error = None
    attempts = 0
    t0 = time.perf_counter()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        attempts = attempt
        try:
            resp = chat_once(session, cfg, messages, tools)
        except Exception as exc:  # noqa: BLE001 —— 网络/HTTP/解析一视同仁
            last_error = "%s: %s" % (type(exc).__name__, exc)
            if attempt < MAX_ATTEMPTS:
                time.sleep(2 * attempt)
            continue
        if not resp["tool_calls"] and not str(resp["content"]).strip():
            last_error = "空输出（finish_reason=%s）" % resp.get("finish_reason")
            if attempt < MAX_ATTEMPTS:
                time.sleep(2 * attempt)
                continue
        return resp, attempts, int(round((time.perf_counter() - t0) * 1000)), None
    return None, attempts, int(round((time.perf_counter() - t0) * 1000)), last_error


# ---------------------------------------------------------------- 主流程
def main(argv=None):
    ap = argparse.ArgumentParser(description="function-calling 对照臂（30 轮）")
    ap.add_argument("--cases", default=CASES_PATH, help="固定输入集路径")
    ap.add_argument("--out-dir", default=OUT_DIR, help="输出目录（默认 evals/out）")
    ap.add_argument("--env-file", default=None, help="显式 .env 路径（只读 key，不打印）")
    ap.add_argument("--model", default=None, help="覆盖 LLM_MODEL")
    ap.add_argument("--base-url", default=None, help="覆盖 LLM_BASE_URL")
    ap.add_argument("--temperature", default=None, help="覆盖 LLM_TEMPERATURE")
    ap.add_argument("--max-tokens", default=None, help="覆盖 LLM_MAX_TOKENS")
    ap.add_argument("--timeout", default=None, help="单次请求超时秒数")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 轮（冒烟用，不算正式臂）")
    ap.add_argument("--dry-run", action="store_true", help="不联网，只校验输入/提示词/工具")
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

    adapted_rules, rule_subs = adapt_rules(rules_text)
    system_prompt = build_system_prompt(cases_doc, adapted_rules)

    if args.dry_run:
        print("[dry] 模型=%s 接口=%s" % (
            args.model or os.environ.get("LLM_MODEL") or DEFAULT_MODEL,
            args.base_url or os.environ.get("LLM_BASE_URL") or DEFAULT_BASE_URL))
        print("[dry] 轮数=%d；system prompt %d 字符；规则 %d→%d 字符"
              % (len(rounds), len(system_prompt), len(rules_text), len(adapted_rules)))
        print("[dry] 工具（%d）：%s；dice_seed=%d；max_tool_rounds=%d"
              % (len(TOOLS), "、".join(TOOL_NAMES), DICE_SEED, MAX_TOOL_ROUNDS))
        print("[dry] 规则适配：%s" % ("；".join(rule_subs) if rule_subs else "无"))
        for i, c in enumerate(rounds, 1):
            print("  [dry] 第 %d 轮 %s · %s · 输入 %d 字" % (i, c["id"], c["scene"], len(c["input"])))
        print("[dry] 校验通过（未联网）")
        return 0

    dotenv = load_dotenv_values(args.env_file)
    cfg = resolve_run_settings(args, dotenv)
    if not cfg["api_key"]:
        if args.env_file:
            print("[err] %s 里没有 DEEPSEEK_API_KEY（key 不会打印）" % args.env_file)
        else:
            print("[err] 缺少 DEEPSEEK_API_KEY：环境变量与本机 .env 都没有（key 不会打印）")
        return 2

    os.makedirs(args.out_dir, exist_ok=True)
    jsonl_path = os.path.join(args.out_dir, JSONL_NAME)
    md_path = os.path.join(args.out_dir, MD_NAME)
    meta_path = os.path.join(args.out_dir, META_NAME)
    error_path = os.path.join(args.out_dir, ERROR_NAME)
    try:
        os.remove(error_path)
    except OSError:
        pass

    started_at = _now_iso()
    cases_sha = sha256_text(json.dumps(cases_doc, ensure_ascii=False, sort_keys=True))
    print("[cfg] 模型=%s 接口=%s temperature=%s max_tokens=%s"
          % (cfg["model"], cfg["base_url"], cfg["temperature"], cfg["max_tokens"]))
    print("[cfg] 轮数=%d；system prompt %d 字符；规则 %d→%d 字符；工具 %s"
          % (len(rounds), len(system_prompt), len(rules_text), len(adapted_rules), "、".join(TOOL_NAMES)))

    state = State(cases_doc["character"])
    rng = random.Random(DICE_SEED)
    toolbox = ToolBox(cases_doc["character"], state, rng)

    session = requests.Session()
    messages = [{"role": "system", "content": system_prompt}]
    records = []
    total_redactions = 0
    tool_counts = {}
    error_payload = None
    forced_final_rounds = 0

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
            "dice_seed": DICE_SEED,
            "max_tool_rounds": MAX_TOOL_ROUNDS,
            "started_at": started_at,
            "cases_sha256": cases_sha,
            "rules_adaptation": rule_subs,
        }
        md_fh.write(_md_header(header_meta) + "\n")
        md_fh.flush()

        print("[run] 开始：%s 轮；输出 %s" % (len(rounds), args.out_dir))
        try:
            for idx, case in enumerate(rounds, 1):
                input_text = str(case["input"])
                messages.append({"role": "user", "content": input_text})
                state_before = state.snapshot()
                t_case = time.perf_counter()
                tool_events = []
                loops = []
                usage_sum = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
                final_text = None
                last_finish = None
                forced_final = False
                tool_rounds = 0
                attempts_total = 0
                case_error = None

                for loop_no in range(1, MAX_TOOL_ROUNDS + 2):
                    offer_tools = TOOLS if loop_no <= MAX_TOOL_ROUNDS else None
                    resp, attempts, loop_latency, loop_error = request_round(
                        session, cfg, messages, offer_tools)
                    attempts_total += attempts
                    if resp is None:
                        case_error = "第 %d 圈请求失败（尝试 %d 次）：%s" % (
                            loop_no, attempts, loop_error)
                        break
                    last_finish = resp.get("finish_reason")
                    usage = resp.get("usage") or {}
                    for key in usage_sum:
                        usage_sum[key] += int(usage.get(key) or 0)
                    tool_calls = resp.get("tool_calls") or []
                    loops.append({
                        "loop": loop_no,
                        "tools_offered": offer_tools is not None,
                        "attempts": attempts,
                        "latency_ms": loop_latency,
                        "usage": {
                            "prompt_tokens": usage.get("prompt_tokens"),
                            "completion_tokens": usage.get("completion_tokens"),
                            "total_tokens": usage.get("total_tokens"),
                        },
                        "tool_calls": len(tool_calls),
                        "finish_reason": last_finish,
                    })
                    if tool_calls:
                        if offer_tools is None:
                            case_error = "第 %d 圈未提供工具却返回 tool_calls" % loop_no
                            break
                        tool_rounds += 1
                        messages.append({
                            "role": "assistant",
                            "content": resp.get("content") or "",
                            "tool_calls": tool_calls,
                        })
                        for call_index, call in enumerate(tool_calls, 1):
                            call_id = str((call or {}).get("id") or "call_%d_%d" % (loop_no, call_index))
                            name, args_raw, parsed_args = parse_tool_call(call)
                            if parsed_args is None:
                                result = {"ok": False, "error": "工具参数不是合法 JSON"}
                            else:
                                result = toolbox.execute(name, parsed_args)
                            tool_counts[name] = tool_counts.get(name, 0) + 1
                            tool_events.append({
                                "tool_round": loop_no,
                                "index": call_index,
                                "id": call_id,
                                "name": name,
                                "args_raw": args_raw,
                                "args": parsed_args,
                                "result": result,
                                "ok": bool(result.get("ok")),
                            })
                            messages.append({
                                "role": "tool",
                                "tool_call_id": call_id,
                                "content": json.dumps(result, ensure_ascii=False),
                            })
                        if loop_no >= MAX_TOOL_ROUNDS:
                            forced_final = True
                        continue

                    final_text = str(resp.get("content") or "")
                    messages.append({"role": "assistant", "content": final_text})
                    break

                latency_ms = int(round((time.perf_counter() - t_case) * 1000))

                if case_error is None and final_text is None:
                    case_error = "未取得最终叙事（finish_reason=%s）" % last_finish

                if case_error is not None:
                    safe_err, n = redact(str(case_error), cfg["api_key"])
                    total_redactions += n
                    error_payload = {
                        "round": idx,
                        "case_id": case.get("id"),
                        "scene": case.get("scene"),
                        "attempts": attempts_total,
                        "latency_ms": latency_ms,
                        "error": safe_err,
                        "at": _now_iso(),
                    }
                    with open(error_path, "w", encoding="utf-8", newline="\n") as ef:
                        json.dump(error_payload, ef, ensure_ascii=False, indent=2)
                        ef.write("\n")
                    print("[fail] 第 %d 轮失败（尝试 %d 次，%d ms）：%s"
                          % (idx, attempts_total, latency_ms, safe_err[:300]))
                    break

                if forced_final:
                    forced_final_rounds += 1

                rec = {
                    "round": idx,
                    "case_id": case.get("id"),
                    "scene": case.get("scene"),
                    "tags": case.get("tags") or [],
                    "input": input_text,
                    "output": final_text,
                    "tool_calls": tool_events,
                    "tool_calls_count": len(tool_events),
                    "tool_rounds": tool_rounds,
                    "forced_final": forced_final,
                    "state_before": state_before,
                    "state": state.snapshot(),
                    "state_changes": State.diff_snapshots(state_before, state.snapshot()),
                    "latency_ms": latency_ms,
                    "attempts": attempts_total,
                    "loops": loops,
                    "usage": usage_sum,
                    "model": cfg["model"],
                    "finish_reason": last_finish,
                    "history_messages": len(messages),
                    "at": _now_iso(),
                }
                safe_rec, n = redact_tree(rec, cfg["api_key"])
                total_redactions += n
                records.append(safe_rec)
                _write_jsonl(jsonl_fh, safe_rec)
                md_fh.write(_md_round(safe_rec) + "\n")
                md_fh.flush()
                print("[%02d/%02d] %s 工具 %d 次 %dms in=%s out=%s"
                      % (idx, len(rounds), case.get("id"), len(tool_events), latency_ms,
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
    tool_calls_total = sum(len(r.get("tool_calls") or []) for r in records)
    meta = {
        "arm": "function_calling",
        "model": cfg["model"],
        "base_url": cfg["base_url"],
        "temperature": cfg["temperature"],
        "max_tokens": cfg["max_tokens"],
        "timeout_s": cfg["timeout"],
        "dice_seed": DICE_SEED,
        "max_tool_rounds": MAX_TOOL_ROUNDS,
        "tools": TOOL_NAMES,
        "system_prompt_chars": len(system_prompt),
        "rules_chars": len(rules_text),
        "rules_adapted_chars": len(adapted_rules),
        "rules_adaptation": rule_subs,
        "cases_file": os.path.relpath(args.cases, TREE_ROOT).replace("\\", "/"),
        "cases_sha256": cases_sha,
        "cases_count": len(cases),
        "rounds_planned": len(rounds),
        "rounds_ok": len(records),
        "tool_calls_total": tool_calls_total,
        "tool_calls_by_name": tool_counts,
        "forced_final_rounds": forced_final_rounds,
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
        "state_after": state.snapshot(),
        "scoring": "none（只产数据，不做自动评分/胜负结论）",
        "exit_code": 0 if (not error_payload and len(records) == len(rounds)) else 4,
    }
    with open(meta_path, "w", encoding="utf-8", newline="\n") as mf:
        json.dump(meta, mf, ensure_ascii=False, indent=2)
        mf.write("\n")

    # 汇总放在 Markdown 末尾（不用二级标题，保证「轮」小节仍是 30 节）
    tool_summary = "、".join("%s %d" % (name, tool_counts.get(name, 0)) for name in TOOL_NAMES)
    footer = "\n".join([
        "",
        "---",
        "",
        "**运行汇总**",
        "",
        "- 完成：%d/%d 轮" % (len(records), len(rounds)),
        "- 工具调用：%d 次（%s）" % (tool_calls_total, tool_summary),
        "- 延迟：p50 %s ms；p95 %s ms；min %s / max %s ms" % (
            meta["latency_ms"]["p50"], meta["latency_ms"]["p95"],
            meta["latency_ms"]["min"], meta["latency_ms"]["max"]),
        "- tokens：in %d / out %d / total %d" % (
            totals["prompt_tokens"], totals["completion_tokens"], totals["total_tokens"]),
        "- 规则适配：%s" % ("；".join(rule_subs) if rule_subs else "无"),
        "- 脱敏命中：%d 处" % total_redactions,
        "- 历史：30 轮全量追加（含工具消息），不裁剪",
        "- 评分：无（本臂只产数据，不做自动评分，不写胜负结论）",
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
    print("[done] %d/%d 完成；工具调用 %d 次；latency p50=%sms p95=%sms；tokens in/out/total=%d/%d/%d"
          % (len(records), len(rounds), tool_calls_total,
             meta["latency_ms"]["p50"], meta["latency_ms"]["p95"],
             totals["prompt_tokens"], totals["completion_tokens"], totals["total_tokens"]))
    print("[done] 转写：%s；记录：%s" % (md_path, jsonl_path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
