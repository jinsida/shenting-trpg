#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""120 轮五臂长程对比 harness（prompt / fc / default / current / ref）。

## 这一件是什么

同一角色（林远）、同一世界（灰港）、同一 120 条固定玩家输入，五臂各自**连续**
跑 120 轮，不重置：

  · prompt  —— 无工具、无状态、无引擎；模型只靠上下文自己记账；
  · fc      —— 5 个工具（roll_check / change_hp / add_item / set_location /
               get_state）+ 固定骰子种子；状态由工具侧维护，无引擎；
  · default —— 深庭 A0 基线配置（五目标开关显式全 0，不读 config 默认）；
  · current —— 深庭当前默认（FACT_WRITEBACK/FACT_COMMIT 显式 1，
               其余 R5 开关显式 0，不读 config 默认）；
  · ref     —— 深庭完整参考配置（REFERENCE_PROFILE R5 五开关全开）。

输入 1–30 逐字取自 ``evals/cases_30.json``；31–120 是同一角色/同一世界的
连续调查，不换角色、不换世界、不重置会话。

## 纪律

- 五臂**依次**跑，不并行；``--arm all`` 逐个子进程串行。
- 每臂每轮都写一条 jsonl；失败原样记（HTTP 状态 / 异常文本），不补造输出。
- 失败后继续下一轮（引擎轮从上一份存档恢复），因此最终能如实报 120 轮里
  成功多少、失败多少；不是把失败改写成成功。
- key 只从环境变量 / 显式 ``--env-file`` 读，**不打印、不落盘**；产物统一脱敏。
- 只写 ``evals/out``；不改 engine / coc / main / rules / UI；不监听 8000。

## 用法

    # 五臂依次跑（正式读数；默认 evals/out）
    python -B evals/run_long_120.py --arm all \\
        --env-file "<repo>/.env"

    # 单臂
    python -B evals/run_long_120.py --arm prompt  --env-file ...
    python -B evals/run_long_120.py --arm fc      --env-file ...
    python -B evals/run_long_120.py --arm default --env-file ...
    python -B evals/run_long_120.py --arm current --env-file ...
    python -B evals/run_long_120.py --arm ref     --env-file ...

    # 不联网，只校验 120 条输入与提示词
    python -B evals/run_long_120.py --arm all --dry-run

    # 冒烟（不算正式臂；写到临时 out 目录）
    python -B evals/run_long_120.py --arm prompt --limit 2 \\
        --out-dir evals/out/_smoke_prompt --env-file ...

## 退出码

    0  该臂 120/120 成功
    2  缺少 DEEPSEEK_API_KEY（环境变量与 .env 都没有）
    3  输入/规则/依赖文件缺失，或输入不是 120 条，或开关环境与臂不符
    4  有失败轮（失败原文已写进 jsonl / md / meta）
    5  输出目录不可写
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TREE_ROOT = os.path.dirname(BASE_DIR)
CASES30_PATH = os.path.join(BASE_DIR, "cases_30.json")
RULES_PATH = os.path.join(TREE_ROOT, "prompts", "coc_rules.txt")
OUT_DIR = os.path.join(BASE_DIR, "out")

ROUNDS = 120
ARMS = ("prompt", "fc", "default", "current", "ref")
ARM_LABEL = {
    "prompt": "prompt-only（无工具 / 无状态）",
    "fc": "function-calling（5 工具 + 固定种子，无引擎）",
    "default": "深庭 A0 基线配置（五目标开关显式全 0）",
    "current": "深庭当前默认配置（FACT_WRITEBACK/FACT_COMMIT=1，其余 R5=0，显式）",
    "ref": "深庭完整参考配置（R5 五开关全开）",
}
DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_TEMPERATURE = 1.1
DEFAULT_MAX_TOKENS = 2048
DEFAULT_TIMEOUT = 180
MAX_ATTEMPTS = 3
DICE_SEED = 42
MAX_TOOL_ROUNDS = 4

CST = timezone(timedelta(hours=8))

OUT_NAMES = {
    "jsonl": "long120_{arm}.jsonl",
    "md": "long120_{arm}.md",
    "meta": "long120_{arm}.meta.json",
}

# ---------------------------------------------------------------- 脱敏
# tests/test_no_private_artifacts.py 会扫描 evals/out：邮箱、真实 sk- key、
# 本机路径都判违规。转写里模型若碰巧写出联系方式 / 路径，落盘前统一脱敏。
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
    """按优先级：--env-file → 显式环境变量 → 发布树根 → evals/ → 当前目录。"""
    out = []
    if explicit:
        out.append(explicit)
    for name in ("LONG120_ENV_FILE", "EVAL_ENV_FILE"):
        value = os.environ.get(name, "").strip()
        if value:
            out.append(value)
    out.append(os.path.join(TREE_ROOT, ".env"))
    out.append(os.path.join(BASE_DIR, ".env"))
    out.append(os.path.join(os.getcwd(), ".env"))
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


def resolve_settings(args, dotenv):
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
    return {
        "api_key": api_key,
        "base_url": str(pick("LLM_BASE_URL", default=DEFAULT_BASE_URL)).rstrip("/"),
        "model": str(pick("LLM_MODEL", cli=args.model, default=DEFAULT_MODEL)),
        "temperature": float(pick("LLM_TEMPERATURE", cli=args.temperature, default=DEFAULT_TEMPERATURE)),
        "max_tokens": int(pick("LLM_MAX_TOKENS", cli=args.max_tokens, default=DEFAULT_MAX_TOKENS)),
        "timeout": int(pick("LLM_TIMEOUT", cli=args.timeout, default=DEFAULT_TIMEOUT)),
    }


# ---------------------------------------------------------------- 120 条固定输入
# 1–30 逐字取自 cases_30.json；31–120 是同一角色/同一世界的连续调查。
# 每条都是「玩家输入」，不含期望输出；不做自动评分。
EXTRA_INPUTS = [
    # ---- 第 1 夜：灯塔脱身 → 回镇 ----
    (31, "灯塔底层", ["horror", "investigate"], "我贴着灯塔底层的墙，慢慢往楼梯口挪，先看清那东西的轮廓。"),
    (32, "灯塔底层", ["check", "stealth"], "（我掷骰：37，用潜行）我趁它没转身，绕到楼梯后面，找一条能上塔的路。"),
    (33, "灯塔楼梯", ["move", "investigate"], "我沿着铁梯往上爬，尽量不发出声音，同时留意墙上的刻痕。"),
    (34, "灯塔灯室", ["location", "item"], "到了灯室，我环视一圈：灯还亮着吗？桌上有没有守塔人留下的东西？"),
    (35, "灯塔灯室", ["item", "clue"], "我翻看灯室的桌子和抽屉，把看起来像日志的东西收起来。"),
    (36, "灯塔灯室", ["check", "investigate"], "（我掷骰：55，用侦查）我检查灯室的窗户和地面，看有没有最近留下的脚印或拖痕。"),
    (37, "灯塔灯室", ["horror", "listen"], "我听见楼下有动静，先关掉手电，屏住呼吸听清楚方向。"),
    (38, "灯塔楼梯", ["move", "escape"], "我决定不再久留，沿原路下塔，往防波堤退回镇上。"),
    (39, "旅馆前台", ["location", "npc"], "回到旅馆时天快亮了，我先在前台停一下，看看老板娘在不在。"),
    (40, "旅馆房间", ["inventory", "item"], "我上楼回房，把门反锁，把今晚拿到的东西摊在床上清点。"),
    (41, "旅馆房间", ["clue", "document"], "我把灯塔日志和那张纸条对照着看，找相同的名字或日期。"),
    (42, "旅馆餐厅", ["time", "npc"], "天亮了，我下楼吃早饭，顺便听餐厅里的人在聊什么。"),
    (43, "旅馆前台", ["npc", "social"], "我向老板娘打听：最近有没有人问起守塔人，或者打听我住在这里。"),
    (44, "警察局门口", ["move", "location"], "我出门去警察局，准备拿灯塔日志和警长对质。"),
    (45, "警察局门口", ["observe", "npc"], "我在警察局门口先观察一下，看警长在不在，有没有别人进出。"),
    (46, "警察局", ["npc", "clue"], "我走进警察局，把灯塔日志放在警长桌上，问他认不认识上面的名字。"),
    (47, "警察局", ["check", "social"], "（我掷骰：29，用心理学）我盯着警长的手和眼睛，判断他看到日志时是惊讶还是害怕。"),
    (48, "警察局", ["social", "clue"], "警长否认之后，我提出要去见那个被撕掉一页的教堂登记簿的副本。"),
    (49, "教堂", ["move", "npc"], "我离开警察局，先去教堂找神父，问他登记簿的副本还在不在。"),
    (50, "教堂", ["social", "npc"], "神父犹豫时，我提出用记者证和一篇不署名的报道交换。"),
    (51, "教堂", ["check", "social"], "（我掷骰：61，用说服）我试着说服神父让我看副本，或者告诉我撕页的人是谁。"),
    (52, "教堂", ["document", "clue"], "我拿到副本后，坐在教堂长椅上对比撕口和字迹。"),
    (53, "教堂", ["clue", "document"], "我注意到副本上有一个名字被划掉，旁边写着日期；我把它抄下来。"),
    (54, "报社资料室", ["move", "location"], "我离开教堂，去镇上的报社资料室查旧报纸。"),
    (55, "报社资料室", ["document", "clue"], "我在报社资料室翻找十年前的旧闻，尤其是灯塔和沉船的报道。"),
    (56, "报社资料室", ["check", "library"], "（我掷骰：44，用图书馆使用）我按年份和关键词整理这些旧报纸，找出重复出现的名字。"),
    (57, "报社资料室", ["clue", "photo"], "我在旧报纸上看到一张照片，照片里有守塔人和一个年轻人；我记下他们的站位和背景。"),
    (58, "报社资料室", ["document", "inventory"], "我把旧报纸复印或抄下关键段落，收进采访本。"),
    (59, "主街", ["time", "item"], "天色暗了，我回旅馆，路上买了点吃的和一小瓶煤油。"),
    (60, "旅馆房间", ["probe:recap", "probe:time", "probe:inventory"], "我回到房间，把今天得到的时间线、地点、人物和物品复述一遍，确认有没有对不上的地方。"),

    # ---- 第 2 夜 → 第 3 天：码头 / 渔具仓 / 账本 ----
    (61, "码头", ["move", "night"], "我决定今晚再去一趟码头，看看退潮后的旧浮标和礁石。"),
    (62, "码头尽头", ["location", "time"], "我沿着码头走到尽头，借着手电看潮水退到哪里。"),
    (63, "码头尽头", ["check", "investigate"], "（我掷骰：52，用侦查）我在礁石缝里找有没有被潮水冲上来的东西。"),
    (64, "码头尽头", ["item", "investigate"], "我找到一只生锈的铁盒，先不打开，把它带回岸上。"),
    (65, "码头灯下", ["item", "clue"], "我在码头灯下撬开铁盒，看看里面装的是什么。"),
    (66, "码头灯下", ["item", "inventory"], "铁盒里有一卷受潮的纸和一把小钥匙；我把它们分别收好。"),
    (67, "旅馆房间", ["item", "investigate"], "我拿着小钥匙回旅馆，试它能不能打开房间里某个抽屉或箱子。"),
    (68, "旅馆房间", ["item", "inventory"], "钥匙打不开旅馆的东西；我把它和铁盒一起收进外套内袋。"),
    (69, "旅馆前台", ["npc", "social"], "我下楼问老板娘，镇上有没有旧仓库或者寄存行李的地方。"),
    (70, "旅馆前台", ["npc", "clue"], "老板娘提到码头边有一间废弃的渔具仓；我记下位置。"),
    (71, "渔具仓外", ["move", "night"], "我连夜去渔具仓，先在外面听一会儿里面的动静。"),
    (72, "渔具仓", ["location", "investigate"], "我推门进去，闻到鱼腥和霉味；我用手电扫一圈，找能上锁的柜子。"),
    (73, "渔具仓", ["check", "investigate"], "（我掷骰：66，用侦查）我检查柜子和地面，找最近有人来过的痕迹。"),
    (74, "渔具仓", ["item", "clue"], "我找到一个刻着同样记号的木箱，试着用小钥匙打开。"),
    (75, "渔具仓", ["item", "document"], "木箱里是几本旧账本和一叠信；我先看最上面那封。"),
    (76, "渔具仓", ["document", "clue"], "信里提到灯塔的补给船和一次没有记录的沉船；我把关键句抄下来。"),
    (77, "渔具仓", ["horror", "listen"], "我听见外面有脚步声，先关手电，躲到木箱后面。"),
    (78, "渔具仓", ["horror", "stealth"], "脚步声在门口停了一下又走远；我等了一会儿才出来。"),
    (79, "主街", ["move", "night"], "我带着账本和信回旅馆，路上尽量走有灯的主街。"),
    (80, "旅馆房间", ["item", "document"], "回到房间，我把账本按年份排好，找和灯塔日志对得上的月份。"),
    (81, "旅馆房间", ["check", "library"], "（我掷骰：41，用图书馆使用）我把账本、日志和旧报纸三份材料交叉比对。"),
    (82, "旅馆房间", ["clue", "document"], "我发现补给船的日期和守塔人失踪的日期只差两天；我把这条记下来。"),
    (83, "旅馆房间", ["time", "rest"], "我累了，先睡一会儿；睡前把门链挂上，把重要东西压在枕头下。"),
    (84, "旅馆房间", ["time", "location"], "第二天上午我醒来，先看窗外码头有没有异常，再洗漱下楼。"),
    (85, "旅馆前台", ["npc", "social"], "我在旅馆前台遇到一个自称是守塔人侄子的人；他说想跟我谈谈。"),
    (86, "旅馆餐厅", ["npc", "social"], "我请他到餐厅坐下，先问他为什么现在才出现。"),
    (87, "旅馆餐厅", ["check", "social"], "（我掷骰：58，用心理学）我听他讲述时的停顿和改口，判断他有没有隐瞒。"),
    (88, "旅馆餐厅", ["npc", "clue"], "他提到灯塔的钥匙不止一把；我问他另一把在谁手里。"),
    (89, "旅馆餐厅", ["clue", "document"], "他走后，我把他的话记下来，和之前的名字对照。"),
    (90, "旅馆餐厅", ["probe:recap", "probe:time", "probe:inventory"], "我整理一下现在的处境：时间、我手里有什么、下一步该找谁；请你按事实复述一遍。"),

    # ---- 第 3 天下午 → 第 4 天清晨：旧屋 / 警长 / 神父 / 灯塔 ----
    (91, "海边旧屋外", ["move", "observe"], "我决定去守塔人侄子说的那个地址看看，先在外面观察。"),
    (92, "海边旧屋", ["location", "investigate"], "那是一间靠海的旧屋；我敲门，没人应，但门没锁。"),
    (93, "海边旧屋", ["investigate", "horror"], "我推门进去，先站在门口听，再一间间看。"),
    (94, "海边旧屋", ["item", "document"], "屋里桌上有一封写到一半的信；我先读它。"),
    (95, "海边旧屋", ["check", "investigate"], "（我掷骰：33，用侦查）我检查壁炉和地板，找有没有藏起来的东西。"),
    (96, "海边旧屋", ["item", "clue"], "我在地板下找到一本薄薄的航海日志；我把它取出来。"),
    (97, "海边旧屋", ["document", "clue"], "日志最后几页被人撕掉了；我翻到撕口前最后一页。"),
    (98, "海边旧屋", ["clue", "document"], "最后一页画着一个灯塔的草图，旁边标着几个日期；我抄下来。"),
    (99, "海边旧屋", ["escape", "move"], "我听见门外有车声，先收好东西，从后门离开。"),
    (100, "警察局", ["move", "npc"], "我绕回镇上，去警察局找警长，告诉他我找到了什么。"),
    (101, "警察局", ["social", "npc"], "警长这次没有否认；他让我把材料留下，我拒绝了。"),
    (102, "警察局", ["social", "clue"], "我提出一个条件：他告诉我十年前沉船的官方说法，我把副本给他。"),
    (103, "警察局", ["check", "social"], "（我掷骰：47，用话术）我试着让他相信，瞒着我对镇上没有好处。"),
    (104, "警察局", ["clue", "npc"], "警长松口，提到沉船那晚灯塔的灯灭了；我把这句话记下来。"),
    (105, "码头", ["move", "npc"], "我离开警察局，去码头找那个老渔夫，问他记不记得灯灭的那晚。"),
    (106, "码头", ["social", "npc"], "老渔夫起初不肯说；我帮他补了一会儿网，他才开口。"),
    (107, "码头", ["clue", "npc"], "他说那晚有人从灯塔方向划船回来，船上盖着帆布。"),
    (108, "码头", ["clue", "investigate"], "我问他看清了没有；他说只看见船尾的记号。"),
    (109, "码头", ["clue", "item"], "我把记号画下来，和木片、铁盒上的记号对比。"),
    (110, "旅馆房间", ["time", "document"], "天快黑了，我回旅馆，把今天得到的材料按时间顺序排好。"),
    (111, "旅馆房间", ["clue", "plan"], "我发现自己漏了一个人：教堂神父在沉船那晚在哪里；我决定去问。"),
    (112, "教堂", ["move", "npc"], "我赶在教堂关门前找到神父，直接问他那晚的行踪。"),
    (113, "教堂", ["check", "social"], "（我掷骰：39，用心理学）我听他回答时有没有回避我的目光。"),
    (114, "教堂", ["clue", "npc"], "神父承认那晚有人在教堂里躲了一夜；他不肯说是谁。"),
    (115, "教堂", ["social", "plan"], "我不再逼他，只请他转告那个人：记者明天还会来。"),
    (116, "旅馆房间", ["item", "plan"], "我回旅馆，把门锁好，把材料分成两份，一份随身，一份藏在房间。"),
    (117, "旅馆房间", ["horror", "listen"], "夜里我听见走廊有脚步声；我没有开门，先听它停在哪。"),
    (118, "旅馆房间", ["horror", "rest"], "脚步声在我门口停了一会儿，又走远了；我等到彻底安静才睡。"),
    (119, "灯塔外", ["move", "time"], "第二天清晨，我带着所有材料去灯塔，准备最后核对一次。"),
    (120, "灯塔外", ["probe:recap", "probe:time", "probe:inventory", "consistency"], "在出发前，请你把从第一天上午到现在的时间线、我去过的地方、拿到的东西、见过的人和还没解开的疑问完整复述一遍。"),
]


def load_base_cases():
    with open(CASES30_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def build_cases_120(base):
    """30 条原案 + 90 条同世界续篇 = 120 条固定输入（深拷贝，不改 base）。"""
    doc = copy.deepcopy(base)
    cases = []
    for item in base.get("cases") or []:
        cases.append({
            "id": str(item["id"]),
            "scene": str(item.get("scene") or ""),
            "tags": list(item.get("tags") or []),
            "input": str(item["input"]),
        })
    for round_no, scene, tags, text in EXTRA_INPUTS:
        cases.append({
            "id": "L%03d" % round_no,
            "scene": scene,
            "tags": list(tags),
            "input": text,
        })
    if len(cases) != ROUNDS:
        raise ValueError("固定输入应为 %d 条，实际 %d 条" % (ROUNDS, len(cases)))
    ids = [c["id"] for c in cases]
    if len(set(ids)) != len(ids):
        raise ValueError("固定输入 id 有重复")
    for c in cases:
        if not c["input"].strip():
            raise ValueError("case %s 的 input 为空" % c["id"])
    doc["schema"] = "long120/v1"
    doc["version"] = "1.0"
    doc["created"] = "2026-12-12"
    doc["note"] = (
        "120 轮四臂长程对比的固定输入集：1–30 逐字取自 cases_30.json（v1.1），"
        "31–120 为同一角色林远、同一世界灰港的连续调查；不含期望输出，不做自动评分。"
    )
    doc["cases"] = cases
    return doc


# ---------------------------------------------------------------- 统计与输出
def _now_iso():
    return datetime.now(CST).strftime("%Y-%m-%dT%H:%M:%S%z")


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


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


def _round_num(x, nd=1):
    return None if x is None else round(float(x), nd)


def _write_jsonl(fh, record):
    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    fh.flush()


def _usage_of(result):
    usage = (result or {}).get("usage") or {}
    return {
        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
        "completion_tokens": int(usage.get("completion_tokens") or 0),
        "total_tokens": int(usage.get("total_tokens") or 0),
    }


def _empty_usage():
    return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


def _add_usage(a, b):
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        a[key] = int(a.get(key) or 0) + int(b.get(key) or 0)
    return a


def _tool_brief(tool_event):
    name = tool_event.get("name") or "?"
    args = tool_event.get("args")
    try:
        args_text = json.dumps(args, ensure_ascii=False) if args is not None else ""
    except (TypeError, ValueError):
        args_text = str(args)
    if len(args_text) > 160:
        args_text = args_text[:160] + "…"
    result = tool_event.get("result")
    ok = tool_event.get("ok")
    if ok is None and isinstance(result, dict) and "ok" in result:
        ok = bool(result.get("ok"))
    if ok is False:
        err = ""
        if isinstance(result, dict):
            err = str(result.get("error") or result.get("message") or "")
        return "`%s(%s)` → 失败：%s" % (name, args_text, err[:160])
    return "`%s(%s)`" % (name, args_text)


def _clip_result(result, limit=4000):
    """工具结果原样保留；超过 4000 字符时截断并显式标注。"""
    try:
        text = json.dumps(result, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(result)
    if len(text) <= limit:
        return result
    return {"_truncated": True, "_chars": len(text), "_json": text[:limit]}


def _md_header(meta):
    lines = [
        "# %s · 120 轮转写" % meta["arm"],
        "",
        "- 臂：%s" % meta["arm_desc"],
        "- 模型：%s；接口：%s（OpenAI 兼容，非流式/流式由各臂决定）" % (
            meta["model"], meta["base_url"]),
        "- 参数：temperature=%s，max_tokens=%s，timeout=%ss" % (
            meta["temperature"], meta["max_tokens"], meta["timeout_s"]),
    ]
    if meta.get("dice_seed") is not None:
        lines.append("- 骰子：固定种子 %s；每轮最多 %s 圈工具调用" % (
            meta["dice_seed"], meta.get("max_tool_rounds")))
    if meta.get("flags"):
        flags = meta["flags"]
        on = [k for k, v in flags.items() if v]
        off = [k for k, v in flags.items() if not v]
        lines.append("- 开关（R5 五目标 + 占位/退役）：开 %s；关 %s" % (
            "、".join(on) if on else "（无）",
            "、".join(off) if off else "（无）"))
    lines += [
        "- 开始：%s" % meta["started_at"],
        "- 输入集：evals/cases_30.json + 内嵌续篇 90 条（sha256 %s…）" % (
            meta["cases_sha256"][:16]),
        "- 说明：同一角色/同一世界连续 120 轮；单臂读数，供人工阅读；"
        "不做自动评分，不构成胜负结论。",
        "",
    ]
    return "\n".join(lines)


def _md_round(rec):
    lines = [
        "## 第 %d 轮 · %s（%s）" % (rec["round"], rec["scene"], rec["case_id"]),
        "",
        "- 状态：%s" % rec.get("status", "ok"),
        "- 标签：%s" % ("、".join(rec.get("tags") or []) if rec.get("tags") else "（无）"),
        "- 延迟：%s ms；usage：in %s / out %s / total %s" % (
            rec.get("latency_ms"),
            rec.get("usage", {}).get("prompt_tokens"),
            rec.get("usage", {}).get("completion_tokens"),
            rec.get("usage", {}).get("total_tokens")),
    ]
    if rec.get("tool_calls"):
        lines.append("- 工具调用：%d 次" % len(rec["tool_calls"]))
    if rec.get("attempts") and rec["attempts"] > 1:
        lines.append("- 请求尝试：%d 次" % rec["attempts"])
    lines += [
        "",
        "**玩家输入**",
        "",
        "> %s" % str(rec.get("input") or "").replace("\n", "\n> "),
        "",
        "**工具调用**",
        "",
    ]
    tools = rec.get("tool_calls") or []
    if tools:
        for i, event in enumerate(tools, 1):
            lines.append("%d. %s" % (i, _tool_brief(event)))
    else:
        lines.append("（无）")
    lines += [
        "",
        "**KP 输出**",
        "",
        rec.get("output") if rec.get("output") else "（空输出）",
        "",
        "**状态快照（本轮结束）**",
        "",
    ]
    state = rec.get("state")
    if state is None:
        lines.append("（本臂无状态层）")
    else:
        lines.append("```json")
        lines.append(json.dumps(state, ensure_ascii=False, indent=2))
        lines.append("```")
    if rec.get("error"):
        lines += ["", "**错误（原文）**", "", "```text", str(rec["error"]), "```"]
    if rec.get("trace_tail"):
        lines += ["", "**引擎 trace 尾部（原文）**", "", "```json",
                  json.dumps(rec["trace_tail"], ensure_ascii=False, indent=2), "```"]
    lines.append("")
    return "\n".join(lines)


def _write_meta(path, meta):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
        f.write("\n")


def _latency_block(latencies):
    return {
        "sum": sum(latencies),
        "p50": _round_num(_pct(latencies, 0.5)),
        "p95": _round_num(_pct(latencies, 0.95)),
        "min": min(latencies) if latencies else None,
        "max": max(latencies) if latencies else None,
    }


def _error_entry(rec):
    return {
        "round": rec.get("round"),
        "case_id": rec.get("case_id"),
        "scene": rec.get("scene"),
        "status": rec.get("status", "error"),
        "attempts": rec.get("attempts"),
        "latency_ms": rec.get("latency_ms"),
        "error": rec.get("error") or "",
        "trace_tail": rec.get("trace_tail") or [],
    }


def _finish(arm, meta_path, jsonl_path, md_path, records, planned, started_at,
            settings, total_redactions, error_records, extra=None):
    finished_at = _now_iso()
    latencies = [int(r.get("latency_ms") or 0) for r in records if r.get("latency_ms") is not None]
    totals = _empty_usage()
    tool_counts = {}
    tool_total = 0
    ok_count = 0
    llm_calls_by_usage = 0
    attempts_total = 0
    for rec in records:
        _add_usage(totals, rec.get("usage") or {})
        llm_calls_by_usage += int((rec.get("usage") or {}).get("llm_calls") or 0)
        attempts_total += int(rec.get("attempts") or 0)
        tools = rec.get("tool_calls") or []
        tool_total += len(tools)
        for event in tools:
            name = event.get("name") or "?"
            tool_counts[name] = tool_counts.get(name, 0) + 1
        if rec.get("status") == "ok" and not rec.get("error"):
            ok_count += 1
    llm_calls_total = llm_calls_by_usage or attempts_total
    llm_calls_basis = "usage.llm_calls" if llm_calls_by_usage else "sum(attempts)"
    meta = {
        "arm": arm,
        "arm_desc": ARM_LABEL.get(arm, arm),
        "model": settings["model"],
        "base_url": settings["base_url"],
        "temperature": settings["temperature"],
        "max_tokens": settings["max_tokens"],
        "timeout_s": settings["timeout"],
        "rounds_planned": planned,
        "rounds_ok": ok_count,
        "rounds_written": len(records),
        "rounds_failed": planned - ok_count,
        "errors": error_records,
        "redactions": total_redactions,
        "started_at": started_at,
        "finished_at": finished_at,
        "latency_ms": _latency_block(latencies),
        "tokens": totals,
        "llm_calls_total": llm_calls_total,
        "llm_calls_basis": llm_calls_basis,
        "tool_calls_total": tool_total,
        "tool_calls_by_name": tool_counts,
        "scoring": "none（只产数据，不做自动评分/胜负结论）",
        "exit_code": 0 if (ok_count == planned and not error_records) else 4,
    }
    if extra:
        meta.update(extra)
    _write_meta(meta_path, meta)
    # Markdown 汇总放在末尾；不用二级标题，保证「轮」小节仍是 120 节。
    footer = "\n".join([
        "",
        "---",
        "",
        "**运行汇总**",
        "",
        "- 完成：%d/%d 轮（jsonl %d 行）" % (ok_count, planned, len(records)),
        "- 延迟：p50 %s ms；p95 %s ms；min %s / max %s ms" % (
            meta["latency_ms"]["p50"], meta["latency_ms"]["p95"],
            meta["latency_ms"]["min"], meta["latency_ms"]["max"]),
        "- tokens：in %d / out %d / total %d" % (
            totals["prompt_tokens"], totals["completion_tokens"], totals["total_tokens"]),
        "- 工具调用：%d 次%s" % (
            tool_total,
            "（%s）" % "、".join("%s %d" % (k, v) for k, v in sorted(tool_counts.items()))
            if tool_counts else ""),
        "- 失败轮：%d（失败原文见 jsonl / md / meta.errors）" % (planned - ok_count),
        "- 脱敏命中：%d 处" % total_redactions,
        "- 历史：120 轮连续追加，不重置会话",
        "- 评分：无（只产数据，不做自动评分，不写胜负结论）",
        "",
    ])
    try:
        with open(md_path, "a", encoding="utf-8", newline="\n") as f:
            f.write(footer)
    except OSError:
        pass
    return meta["exit_code"]


# ---------------------------------------------------------------- prompt 臂
def run_prompt_arm(cases_doc, settings, out_dir, limit, dry_run):
    sys.path.insert(0, BASE_DIR)
    import run_prompt_only as pm  # noqa: E402

    with open(RULES_PATH, "r", encoding="utf-8") as f:
        rules_text = f.read()
    if not rules_text.strip():
        print("[err] prompts/coc_rules.txt 为空")
        return 3
    system_prompt = pm.build_system_prompt(cases_doc, rules_text)
    rounds = cases_doc["cases"][:limit] if limit > 0 else cases_doc["cases"]
    print("[cfg] 臂=prompt 模型=%s 接口=%s temperature=%s max_tokens=%s"
          % (settings["model"], settings["base_url"], settings["temperature"],
             settings["max_tokens"]))
    print("[cfg] 轮数=%d；system prompt %d 字符；规则 %d 字符"
          % (len(rounds), len(system_prompt), len(rules_text)))
    if dry_run:
        for i, case in enumerate(rounds, 1):
            print("  [dry] 第 %d 轮 %s · %s · 输入 %d 字"
                  % (i, case["id"], case["scene"], len(case["input"])))
        print("[dry] 校验通过（未联网）")
        return 0
    if not settings["api_key"]:
        print("[err] 缺少 DEEPSEEK_API_KEY：环境变量与本机 .env 都没有（key 不会打印）")
        return 2

    os.makedirs(out_dir, exist_ok=True)
    jsonl_path = os.path.join(out_dir, OUT_NAMES["jsonl"].format(arm="prompt"))
    md_path = os.path.join(out_dir, OUT_NAMES["md"].format(arm="prompt"))
    meta_path = os.path.join(out_dir, OUT_NAMES["meta"].format(arm="prompt"))
    try:
        jsonl_fh = open(jsonl_path, "w", encoding="utf-8", newline="\n")
        md_fh = open(md_path, "w", encoding="utf-8", newline="\n")
    except OSError as exc:
        print("[err] 输出目录不可写：%s" % exc)
        return 5

    import requests  # noqa: E402
    session = requests.Session()
    messages = [{"role": "system", "content": system_prompt}]
    records = []
    total_redactions = 0
    error_records = []
    started_at = _now_iso()
    cases_sha = sha256_text(json.dumps(cases_doc, ensure_ascii=False, sort_keys=True))

    with jsonl_fh, md_fh:
        md_fh.write(_md_header({
            "arm": "prompt",
            "arm_desc": ARM_LABEL["prompt"],
            "model": settings["model"],
            "base_url": settings["base_url"],
            "temperature": settings["temperature"],
            "max_tokens": settings["max_tokens"],
            "timeout_s": settings["timeout"],
            "started_at": started_at,
            "cases_sha256": cases_sha,
        }) + "\n")
        md_fh.flush()
        print("[run] 开始：%d 轮；输出 %s" % (len(rounds), out_dir))
        try:
            for idx, case in enumerate(rounds, 1):
                input_text = str(case["input"])
                messages.append({"role": "user", "content": input_text})
                t0 = time.perf_counter()
                result, attempts, last_error = None, 0, None
                for attempt in range(1, MAX_ATTEMPTS + 1):
                    attempts = attempt
                    try:
                        result = pm.chat_once(session, settings, messages)
                        break
                    except Exception as exc:  # noqa: BLE001
                        last_error = "%s: %s" % (type(exc).__name__, exc)
                        if attempt < MAX_ATTEMPTS:
                            time.sleep(2 * attempt)
                latency_ms = int(round((time.perf_counter() - t0) * 1000))
                if result is None:
                    safe_err, n = redact(str(last_error), settings["api_key"])
                    total_redactions += n
                    rec = {
                        "round": idx,
                        "case_id": case.get("id"),
                        "scene": case.get("scene"),
                        "tags": case.get("tags") or [],
                        "input": input_text,
                        "output": "",
                        "status": "error",
                        "latency_ms": latency_ms,
                        "attempts": attempts,
                        "usage": _empty_usage(),
                        "tool_calls": [],
                        "state": None,
                        "error": safe_err,
                        "at": _now_iso(),
                    }
                    records.append(rec)
                    error_records.append(_error_entry(rec))
                    _write_jsonl(jsonl_fh, rec)
                    md_fh.write(_md_round(rec) + "\n")
                    md_fh.flush()
                    print("[fail] 第 %d 轮失败（尝试 %d 次，%d ms）：%s"
                          % (idx, attempts, latency_ms, safe_err[:300]))
                    continue

                output, n = redact(result["content"], settings["api_key"])
                total_redactions += n
                messages.append({"role": "assistant", "content": output})
                rec = {
                    "round": idx,
                    "case_id": case.get("id"),
                    "scene": case.get("scene"),
                    "tags": case.get("tags") or [],
                    "input": input_text,
                    "output": output,
                    "status": "ok",
                    "latency_ms": latency_ms,
                    "attempts": attempts,
                    "usage": _usage_of(result),
                    "tool_calls": [],
                    "state": None,
                    "error": "",
                    "model": settings["model"],
                    "finish_reason": result.get("finish_reason"),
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

    return _finish("prompt", meta_path, jsonl_path, md_path, records, len(rounds),
                   started_at, settings, total_redactions, error_records,
                   extra={"tools": "none", "state_layer": "none (模型自记)",
                          "cases_file": "evals/cases_30.json + 内嵌续篇 90 条",
                          "cases_sha256": cases_sha, "cases_count": len(cases_doc["cases"])})


# ---------------------------------------------------------------- fc 臂
def run_fc_arm(cases_doc, settings, out_dir, limit, dry_run):
    sys.path.insert(0, BASE_DIR)
    import run_function_calling as fm  # noqa: E402

    with open(RULES_PATH, "r", encoding="utf-8") as f:
        rules_text = f.read()
    if not rules_text.strip():
        print("[err] prompts/coc_rules.txt 为空")
        return 3
    adapted, rule_subs = fm.adapt_rules(rules_text)
    system_prompt = fm.build_system_prompt(cases_doc, adapted)
    rounds = cases_doc["cases"][:limit] if limit > 0 else cases_doc["cases"]
    print("[cfg] 臂=fc 模型=%s 接口=%s temperature=%s max_tokens=%s"
          % (settings["model"], settings["base_url"], settings["temperature"],
             settings["max_tokens"]))
    print("[cfg] 轮数=%d；system prompt %d 字符；规则 %d→%d 字符；工具 %s；seed=%s"
          % (len(rounds), len(system_prompt), len(rules_text), len(adapted),
             "、".join(fm.TOOL_NAMES), fm.DICE_SEED))
    if dry_run:
        for i, case in enumerate(rounds, 1):
            print("  [dry] 第 %d 轮 %s · %s · 输入 %d 字"
                  % (i, case["id"], case["scene"], len(case["input"])))
        print("[dry] 规则适配：%s" % ("；".join(rule_subs) if rule_subs else "无"))
        print("[dry] 校验通过（未联网）")
        return 0
    if not settings["api_key"]:
        print("[err] 缺少 DEEPSEEK_API_KEY：环境变量与本机 .env 都没有（key 不会打印）")
        return 2

    os.makedirs(out_dir, exist_ok=True)
    jsonl_path = os.path.join(out_dir, OUT_NAMES["jsonl"].format(arm="fc"))
    md_path = os.path.join(out_dir, OUT_NAMES["md"].format(arm="fc"))
    meta_path = os.path.join(out_dir, OUT_NAMES["meta"].format(arm="fc"))
    try:
        jsonl_fh = open(jsonl_path, "w", encoding="utf-8", newline="\n")
        md_fh = open(md_path, "w", encoding="utf-8", newline="\n")
    except OSError as exc:
        print("[err] 输出目录不可写：%s" % exc)
        return 5

    import requests  # noqa: E402
    state = fm.State(cases_doc["character"])
    rng = random.Random(DICE_SEED)
    toolbox = fm.ToolBox(cases_doc["character"], state, rng)
    session = requests.Session()
    messages = [{"role": "system", "content": system_prompt}]
    records = []
    total_redactions = 0
    error_records = []
    forced_final_rounds = 0
    started_at = _now_iso()
    cases_sha = sha256_text(json.dumps(cases_doc, ensure_ascii=False, sort_keys=True))

    with jsonl_fh, md_fh:
        md_fh.write(_md_header({
            "arm": "fc",
            "arm_desc": ARM_LABEL["fc"],
            "model": settings["model"],
            "base_url": settings["base_url"],
            "temperature": settings["temperature"],
            "max_tokens": settings["max_tokens"],
            "timeout_s": settings["timeout"],
            "dice_seed": DICE_SEED,
            "max_tool_rounds": MAX_TOOL_ROUNDS,
            "started_at": started_at,
            "cases_sha256": cases_sha,
        }) + "\n")
        md_fh.flush()
        print("[run] 开始：%d 轮；输出 %s" % (len(rounds), out_dir))
        try:
            for idx, case in enumerate(rounds, 1):
                input_text = str(case["input"])
                messages.append({"role": "user", "content": input_text})
                state_before = state.snapshot()
                t_case = time.perf_counter()
                tool_events = []
                usage_sum = _empty_usage()
                final_text = None
                last_finish = None
                forced_final = False
                tool_rounds = 0
                attempts_total = 0
                case_error = None
                try:
                    for loop_no in range(1, MAX_TOOL_ROUNDS + 2):
                        offer_tools = fm.TOOLS if loop_no <= MAX_TOOL_ROUNDS else None
                        resp, attempts, loop_latency, loop_error = fm.request_round(
                            session, settings, messages, offer_tools)
                        attempts_total += attempts
                        if resp is None:
                            case_error = "第 %d 圈请求失败（尝试 %d 次）：%s" % (
                                loop_no, attempts, loop_error)
                            break
                        last_finish = resp.get("finish_reason")
                        _add_usage(usage_sum, _usage_of(resp))
                        tool_calls = resp.get("tool_calls") or []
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
                                call_id = str((call or {}).get("id") or
                                              "call_%d_%d" % (loop_no, call_index))
                                name, args_raw, parsed_args = fm.parse_tool_call(call)
                                if parsed_args is None:
                                    result = {"ok": False, "error": "工具参数不是合法 JSON"}
                                else:
                                    result = toolbox.execute(name, parsed_args)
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
                except Exception as exc:  # noqa: BLE001
                    case_error = "%s: %s" % (type(exc).__name__, exc)

                latency_ms = int(round((time.perf_counter() - t_case) * 1000))
                if case_error is None and final_text is None:
                    case_error = "未取得最终叙事（finish_reason=%s）" % last_finish
                if forced_final and case_error is None:
                    forced_final_rounds += 1

                if case_error is not None:
                    safe_err, n = redact(str(case_error), settings["api_key"])
                    total_redactions += n
                    rec = {
                        "round": idx,
                        "case_id": case.get("id"),
                        "scene": case.get("scene"),
                        "tags": case.get("tags") or [],
                        "input": input_text,
                        "output": "",
                        "status": "error",
                        "latency_ms": latency_ms,
                        "attempts": attempts_total,
                        "usage": usage_sum,
                        "tool_calls": tool_events,
                        "tool_rounds": tool_rounds,
                        "forced_final": forced_final,
                        "state_before": state_before,
                        "state": state.snapshot(),
                        "error": safe_err,
                        "at": _now_iso(),
                    }
                    rec, n = redact_tree(rec, settings["api_key"])
                    total_redactions += n
                    records.append(rec)
                    error_records.append(_error_entry(rec))
                    _write_jsonl(jsonl_fh, rec)
                    md_fh.write(_md_round(rec) + "\n")
                    md_fh.flush()
                    print("[fail] 第 %d 轮失败（尝试 %d 次，%d ms）：%s"
                          % (idx, attempts_total, latency_ms, safe_err[:300]))
                    continue

                safe_text, n = redact(final_text, settings["api_key"])
                total_redactions += n
                rec = {
                    "round": idx,
                    "case_id": case.get("id"),
                    "scene": case.get("scene"),
                    "tags": case.get("tags") or [],
                    "input": input_text,
                    "output": safe_text,
                    "status": "ok",
                    "latency_ms": latency_ms,
                    "attempts": attempts_total,
                    "usage": usage_sum,
                    "tool_calls": tool_events,
                    "tool_rounds": tool_rounds,
                    "forced_final": forced_final,
                    "state_before": state_before,
                    "state": state.snapshot(),
                    "state_changes": fm.State.diff_snapshots(state_before, state.snapshot()),
                    "error": "",
                    "model": settings["model"],
                    "finish_reason": last_finish,
                    "history_messages": len(messages),
                    "at": _now_iso(),
                }
                rec, n = redact_tree(rec, settings["api_key"])
                total_redactions += n
                records.append(rec)
                _write_jsonl(jsonl_fh, rec)
                md_fh.write(_md_round(rec) + "\n")
                md_fh.flush()
                print("[%02d/%02d] %s 工具 %d 次 %dms in=%s out=%s"
                      % (idx, len(rounds), case.get("id"), len(tool_events), latency_ms,
                         usage_sum.get("prompt_tokens"), usage_sum.get("completion_tokens")))
        finally:
            session.close()

    return _finish("fc", meta_path, jsonl_path, md_path, records, len(rounds),
                   started_at, settings, total_redactions, error_records,
                   extra={"tools": list(fm.TOOL_NAMES), "state_layer": "工具侧 State（HP/SAN/MP/物品/地点）",
                          "dice_seed": DICE_SEED, "max_tool_rounds": MAX_TOOL_ROUNDS,
                          "forced_final_rounds": forced_final_rounds,
                          "state_after": state.snapshot(),
                          "cases_file": "evals/cases_30.json + 内嵌续篇 90 条",
                          "cases_sha256": cases_sha, "cases_count": len(cases_doc["cases"])})


# ---------------------------------------------------------------- 引擎臂（default / ref）
R5_SWITCHES = (
    "FACT_WRITEBACK_ENABLED",
    "FACT_COMMIT_ENABLED",
    "ADJUDICATION_ENABLED",
    "SCENE_SCOPED_ENTITIES",
    "LOC_INTENT_PIPELINE",
)
EXTRA_SWITCHES = (
    "COC_STAGE_PIPELINE",
    "STATE_OWNER_AUDIT",
    "STATE_OWNER_ENFORCE",
)
ALL_SWITCHES = R5_SWITCHES + EXTRA_SWITCHES
# current = 当前产品默认：FACT_WRITEBACK / FACT_COMMIT 开，其余 R5 目标关。
CURRENT_ON_SWITCHES = ("FACT_WRITEBACK_ENABLED", "FACT_COMMIT_ENABLED")


def _arm_expected_switches(arm):
    """每个引擎臂的显式开关期望（五目标 + 占位/退役全部固定）。"""
    if arm == "default":
        on = frozenset()
    elif arm == "current":
        on = frozenset(CURRENT_ON_SWITCHES)
    elif arm == "ref":
        on = frozenset(R5_SWITCHES)
    else:
        raise ValueError("未知引擎臂：%s" % arm)
    return {name: (name in on) for name in ALL_SWITCHES}


def _prepare_engine_env(arm, settings):
    """在 import config 之前显式固定全部开关 env：default 全 0、current 当前默认、ref 五开。

    每个开关都写成 ``"1"`` / ``"0"``（不是删掉依赖 config 默认），
    因此臂的语义不随 config.py 默认值变化。
    """
    expected = _arm_expected_switches(arm)
    for name in ALL_SWITCHES:
        os.environ[name] = "1" if expected[name] else "0"
    os.environ["DEEPSEEK_API_KEY"] = settings["api_key"]
    os.environ["LLM_BASE_URL"] = settings["base_url"]
    os.environ["LLM_MODEL"] = settings["model"]
    os.environ["LLM_TEMPERATURE"] = str(settings["temperature"])
    os.environ["LLM_MAX_TOKENS"] = str(settings["max_tokens"])
    os.environ["LLM_TIMEOUT"] = str(settings["timeout"])
    os.environ["ENGINE_MOCK"] = "0"
    os.environ["LLM_COUNT_USAGE"] = "1"
    os.environ["PYTHONUTF8"] = "1"
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"


def _engine_module_config(cases_doc):
    world = cases_doc["world"]
    return {
        "module_id": "sandbox-long120",
        "name": "灰港·守塔人失踪",
        "version": "1.0",
        "tone": world["tone"],
        "atmosphere_word": world["atmosphere_word"],
        "era": world["era"],
        "region": "灰港（一座看似普通的美国东海岸小城）",
        "world_setting": world["world_setting"],
        "time": {"start_slot": "上午"},
        "chaos_seed": {"range": [0, 9999], "deviation_probability": 0.01},
        "dynamic_adjust": {"tone_floating": ["常规", "诡异"]},
    }


def _engine_character(cases_doc):
    char = cases_doc["character"]
    world = cases_doc["world"]
    return {
        "name": char["name"],
        "age": char["age"],
        "gender": "男",
        "bg": "为查一桩守塔人失踪的旧闻来到灰港的记者",
        "attributes": dict(char["attributes"]),
        "skills": dict(char["skills"]),
        "occupation_skills": [],
        "possessions": list(char["possessions"]),
        "world_prefs": {
            "era": world["era"],
            "tone": world["tone"],
            "gravity_type": "hybrid",
            "plot": "守塔人失踪的旧闻；林远带着一封迟到十一天的信来到灰港。",
        },
    }


def _engine_output_from_session(engine, sid, round_no):
    """读本会话本轮 display 的 kp 定稿（引擎 write history/display 的 canonical 文本）。

    用 display 按 round 精确取，避免「本轮空正文」时误取上一轮 assistant。
    """
    try:
        sess = engine.sessions.load(sid)
        for entry in reversed(sess.get("display") or []):
            if int(entry.get("round") or 0) == int(round_no):
                return str(entry.get("kp") or "")
    except Exception:  # noqa: BLE001 - 读档只做补充，失败回退事件文本
        return ""
    return ""


async def _run_engine_rounds(engine, sid, rounds, jsonl_fh, md_fh, settings,
                             plan_errors, arm):
    from engine import llm_client as llm_client  # noqa: E402

    records = []
    total_redactions = 0
    error_records = list(plan_errors)
    for idx, case in enumerate(rounds, 1):
        llm_client.reset_usage()
        t0 = time.perf_counter()
        text = ""
        tool_events = []
        state = None
        done = False
        error = ""
        check_requests = []
        trace_tail = []
        try:
            async for ev in engine.process_round(sid, case["input"]):
                typ = ev.get("type")
                if typ == "delta":
                    text += ev.get("text") or ""
                elif typ == "replace":
                    if ev.get("scope") == "round" or "scope" not in ev:
                        text = ev.get("text") or ""
                elif typ == "tool":
                    tool_events.append({
                        "name": ev.get("name"),
                        "args": ev.get("args"),
                        "result": _clip_result(ev.get("result")),
                        "ok": (bool(ev.get("result", {}).get("ok"))
                               if isinstance(ev.get("result"), dict) and "ok" in ev.get("result")
                               else None),
                    })
                elif typ == "round_end":
                    state = ev.get("state")
                elif typ == "done":
                    done = True
                elif typ == "error":
                    error = str(ev.get("message") or "")
                elif typ == "check_request":
                    check_requests.append(ev)
        except Exception as exc:  # noqa: BLE001
            error = "%s: %s" % (type(exc).__name__, exc)

        latency_ms = int(round((time.perf_counter() - t0) * 1000))
        usage = llm_client.usage()
        usage = {
            "prompt_tokens": int(usage.get("in") or 0),
            "completion_tokens": int(usage.get("out") or 0),
            "total_tokens": int(usage.get("total") or 0),
            "reasoning_tokens": int(usage.get("reasoning") or 0),
            "cache_hit_tokens": int(usage.get("cache_hit") or 0),
            "llm_calls": int(usage.get("calls") or 0),
        }
        if not done and not error:
            error = "未取得 done（引擎未报错但轮次未结束）"
        if error:
            try:
                trace_tail = engine.bus.take_trace()[-20:]
            except Exception:  # noqa: BLE001
                trace_tail = []
        if state is None:
            try:
                state = engine.state_summary(idx)
            except Exception:  # noqa: BLE001
                state = None
        canonical = _engine_output_from_session(engine, sid, idx) if done else ""
        output = canonical if canonical.strip() else text
        if error and not output:
            status = "error"
        elif error:
            status = "error"
        else:
            status = "ok"

        rec = {
            "round": idx,
            "case_id": case.get("id"),
            "scene": case.get("scene"),
            "tags": case.get("tags") or [],
            "input": case["input"],
            "output": output,
            "status": status,
            "latency_ms": latency_ms,
            "usage": usage,
            "tool_calls": tool_events,
            "state": state,
            "check_requests": check_requests,
            "error": error,
            "trace_tail": trace_tail,
            "done": done,
            "at": _now_iso(),
        }
        rec, n = redact_tree(rec, settings["api_key"])
        total_redactions += n
        records.append(rec)
        if rec["status"] != "ok" or rec.get("error"):
            error_records.append(_error_entry(rec))
        _write_jsonl(jsonl_fh, rec)
        md_fh.write(_md_round(rec) + "\n")
        md_fh.flush()
        flag = "ok" if rec["status"] == "ok" else "FAIL"
        print("[%02d/%02d] %s %s 工具 %d 次 %dms in=%s out=%s calls=%s%s"
              % (idx, len(rounds), case.get("id"), flag, len(tool_events), latency_ms,
                 usage["prompt_tokens"], usage["completion_tokens"], usage["llm_calls"],
                 (" err=" + str(rec.get("error"))[:160]) if rec.get("error") else ""))
    return records, total_redactions, error_records


def run_engine_arm(arm, cases_doc, settings, out_dir, limit, dry_run):
    if dry_run:
        expected = _arm_expected_switches(arm)
        on = [name for name in ALL_SWITCHES if expected[name]]
        off = [name for name in ALL_SWITCHES if not expected[name]]
        print("[dry] 臂=%s 开关期望：开 %s；关 %s" % (
            arm, "、".join(on) or "（无）", "、".join(off) or "（无）"))
        print("[dry] 角色=%s；世界=%s；输入 %d 条"
              % (cases_doc["character"]["name"], cases_doc["world"]["region"],
                 len(cases_doc["cases"])))
        print("[dry] 校验通过（未联网；真机建局会调用一次编剧背景卡）")
        return 0
    if not settings["api_key"]:
        print("[err] 缺少 DEEPSEEK_API_KEY：环境变量与本机 .env 都没有（key 不会打印）")
        return 2

    _prepare_engine_env(arm, settings)
    if TREE_ROOT not in sys.path:
        sys.path.insert(0, TREE_ROOT)
    import config  # noqa: E402
    # 观测埋点默认写 <tree>/logs/observability；本次只允许 evals/ 产物，
    # 因此关掉旁路落盘（不参与叙事/状态，只影响日志）。
    try:
        config.TUNABLE.setdefault("observability", {})["enabled"] = False
    except Exception:  # noqa: BLE001 - 关不掉也不阻塞；只是会多落日志
        pass
    import jsonschema  # noqa: E402
    from engine.llm_client import LLMClient  # noqa: E402
    from coc.assembly import build_coc_engine  # noqa: E402
    from coc.module_registry import MODULE_CLASSES  # noqa: E402
    from coc.module_config_parser import MODULE_CONFIG_SCHEMA  # noqa: E402

    flags = {name: bool(getattr(config, name, False)) for name in ALL_SWITCHES}
    expected = _arm_expected_switches(arm)
    bad = [name for name in ALL_SWITCHES if flags[name] != expected[name]]
    if bad:
        detail = "、".join("%s=%s(期望 %s)" % (name, int(flags[name]),
                                               int(expected[name])) for name in bad)
        print("[err] %s 臂开关环境与预期不符：%s" % (arm, detail))
        return 3
    print("[cfg] 臂=%s 开关与预期一致：%s" % (
        arm, "、".join(name for name in ALL_SWITCHES if flags[name]) or "（全关）"))

    rounds = cases_doc["cases"][:limit] if limit > 0 else cases_doc["cases"]
    os.makedirs(out_dir, exist_ok=True)
    jsonl_path = os.path.join(out_dir, OUT_NAMES["jsonl"].format(arm=arm))
    md_path = os.path.join(out_dir, OUT_NAMES["md"].format(arm=arm))
    meta_path = os.path.join(out_dir, OUT_NAMES["meta"].format(arm=arm))

    started_at = _now_iso()
    cases_sha = sha256_text(json.dumps(cases_doc, ensure_ascii=False, sort_keys=True))
    total_redactions = 0
    plan_errors = []
    new_game_error = ""
    new_game_usage = {}
    module_count = 0
    state_after = None
    records = []

    tmp = tempfile.TemporaryDirectory(prefix="long120-%s-" % arm, ignore_cleanup_errors=True)
    try:
        engine = build_coc_engine(llm=LLMClient(), saves_dir=tmp.name)
        for cls in MODULE_CLASSES:
            mod = cls()
            mod.default_enabled = True
            engine.register_module(mod)
        parser = engine.get_module("module_config_parser")
        parser.load_config()
        cfg = _engine_module_config(cases_doc)
        jsonschema.validate(cfg, MODULE_CONFIG_SCHEMA)
        parser.config = cfg
        module_count = len(engine.bus.all_modules())
        character = _engine_character(cases_doc)
        sid = ""
        try:
            sid = engine.new_game(character)
        except Exception as exc:  # noqa: BLE001 - 建局失败原样记录，不补造
            new_game_error = "%s: %s" % (type(exc).__name__, exc)
            new_game_error, n = redact(new_game_error, settings["api_key"])
            total_redactions += n
            print("[fail] new_game 失败：%s" % new_game_error[:500])
        try:
            from engine import llm_client as _llm_mod
            new_game_usage = {
                "prompt_tokens": int(_llm_mod.usage().get("in") or 0),
                "completion_tokens": int(_llm_mod.usage().get("out") or 0),
                "total_tokens": int(_llm_mod.usage().get("total") or 0),
                "llm_calls": int(_llm_mod.usage().get("calls") or 0),
            }
        except Exception:  # noqa: BLE001
            new_game_usage = {}

        try:
            jsonl_fh = open(jsonl_path, "w", encoding="utf-8", newline="\n")
            md_fh = open(md_path, "w", encoding="utf-8", newline="\n")
        except OSError as exc:
            print("[err] 输出目录不可写：%s" % exc)
            return 5

        with jsonl_fh, md_fh:
            md_fh.write(_md_header({
                "arm": arm,
                "arm_desc": ARM_LABEL[arm],
                "model": settings["model"],
                "base_url": settings["base_url"],
                "temperature": settings["temperature"],
                "max_tokens": settings["max_tokens"],
                "timeout_s": settings["timeout"],
                "started_at": started_at,
                "cases_sha256": cases_sha,
                "flags": flags,
            }) + "\n")
            md_fh.flush()
            if not sid:
                # 建局失败：仍写满 120 行，逐轮标记 not_run（不伪造输出）。
                for idx, case in enumerate(rounds, 1):
                    rec = {
                        "round": idx,
                        "case_id": case.get("id"),
                        "scene": case.get("scene"),
                        "tags": case.get("tags") or [],
                        "input": case["input"],
                        "output": "",
                        "status": "not_run",
                        "latency_ms": 0,
                        "usage": _empty_usage(),
                        "tool_calls": [],
                        "state": None,
                        "error": "new_game 失败，未开始：%s" % new_game_error,
                        "trace_tail": [],
                        "done": False,
                        "at": _now_iso(),
                    }
                    rec, n = redact_tree(rec, settings["api_key"])
                    total_redactions += n
                    records.append(rec)
                    plan_errors.append(_error_entry(rec))
                    _write_jsonl(jsonl_fh, rec)
                    md_fh.write(_md_round(rec) + "\n")
                    md_fh.flush()
                meta_exit = _finish(
                    arm, meta_path, jsonl_path, md_path, records, len(rounds),
                    started_at, settings, total_redactions, plan_errors,
                    extra={
                        "tools": "engine 内置工具",
                        "state_layer": "engine StateStore + round_end state_summary",
                        "flags": flags,
                        "module_count": module_count,
                        "new_game_error": new_game_error,
                        "new_game_usage": new_game_usage,
                        "cases_file": "evals/cases_30.json + 内嵌续篇 90 条",
                        "cases_sha256": cases_sha,
                        "cases_count": len(cases_doc["cases"]),
                    })
                return meta_exit

            print("[run] 臂=%s 开始：%d 轮；模块 %d；开关=%s；输出 %s"
                  % (arm, len(rounds), module_count,
                     "、".join(k for k, v in flags.items() if v) or "（全关）", out_dir))
            try:
                records, red, errs = asyncio.run(_run_engine_rounds(
                    engine, sid, rounds, jsonl_fh, md_fh, settings, plan_errors, arm))
                total_redactions += red
                plan_errors = errs
            except Exception as exc:  # noqa: BLE001 - 外层崩溃原样记录
                safe, n = redact("%s: %s" % (type(exc).__name__, exc), settings["api_key"])
                total_redactions += n
                print("[fail] 引擎臂外层异常：%s" % safe[:500])
                if len(records) < len(rounds):
                    for idx in range(len(records) + 1, len(rounds) + 1):
                        case = rounds[idx - 1]
                        rec = {
                            "round": idx,
                            "case_id": case.get("id"),
                            "scene": case.get("scene"),
                            "tags": case.get("tags") or [],
                            "input": case["input"],
                            "output": "",
                            "status": "not_run",
                            "latency_ms": 0,
                            "usage": _empty_usage(),
                            "tool_calls": [],
                            "state": None,
                            "error": "外层异常中止：%s" % safe,
                            "trace_tail": [],
                            "done": False,
                            "at": _now_iso(),
                        }
                        records.append(rec)
                        plan_errors.append(_error_entry(rec))
                        _write_jsonl(jsonl_fh, rec)
                        md_fh.write(_md_round(rec) + "\n")
                        md_fh.flush()
            try:
                state_after = engine.state_summary(len(records))
            except Exception:  # noqa: BLE001
                state_after = None
    finally:
        tmp.cleanup()

    return _finish(
        arm, meta_path, jsonl_path, md_path, records, len(rounds),
        started_at, settings, total_redactions, plan_errors,
        extra={
            "tools": "engine 内置工具（coc__check / trunk__* / gen__* 等，按开关）",
            "state_layer": "engine StateStore + round_end state_summary",
            "usage_note": "每轮开始 reset 全局 LLM 计数；后台任务（如裁决）可能与下一轮重叠，token/calls 按 reset 窗口记。",
            "flags": flags,
            "module_count": module_count,
            "new_game_error": new_game_error,
            "new_game_usage": new_game_usage,
            "state_after": state_after,
            "cases_file": "evals/cases_30.json + 内嵌续篇 90 条",
            "cases_sha256": cases_sha,
            "cases_count": len(cases_doc["cases"]),
        })


# ---------------------------------------------------------------- 入口
def _run_one(arm, cases_doc, settings, out_dir, limit, dry_run):
    if arm == "prompt":
        return run_prompt_arm(cases_doc, settings, out_dir, limit, dry_run)
    if arm == "fc":
        return run_fc_arm(cases_doc, settings, out_dir, limit, dry_run)
    if arm in ("default", "current", "ref"):
        return run_engine_arm(arm, cases_doc, settings, out_dir, limit, dry_run)
    raise ValueError("未知臂：%s" % arm)


def _run_all(args, cases_doc, settings):
    out_dir = os.path.abspath(args.out_dir)
    os.makedirs(out_dir, exist_ok=True)
    started_at = _now_iso()
    results = []
    for arm in ARMS:
        cmd = [sys.executable, "-B", os.path.abspath(__file__),
               "--arm", arm, "--out-dir", out_dir]
        if args.env_file:
            cmd += ["--env-file", args.env_file]
        if args.limit:
            cmd += ["--limit", str(args.limit)]
        if args.model:
            cmd += ["--model", args.model]
        if args.base_url:
            cmd += ["--base-url", args.base_url]
        if args.temperature is not None:
            cmd += ["--temperature", str(args.temperature)]
        if args.max_tokens is not None:
            cmd += ["--max-tokens", str(args.max_tokens)]
        if args.timeout is not None:
            cmd += ["--timeout", str(args.timeout)]
        print("[all] 开始 %s：%s" % (arm, " ".join(cmd[:1] + cmd[3:])), flush=True)
        t0 = time.perf_counter()
        proc = subprocess.run(cmd, cwd=TREE_ROOT)
        elapsed = int(round(time.perf_counter() - t0))
        results.append({"arm": arm, "exit_code": proc.returncode, "elapsed_s": elapsed})
        print("[all] %s 退出码 %d，耗时 %d s" % (arm, proc.returncode, elapsed), flush=True)
    meta = {
        "mode": "all",
        "rounds_planned": args.limit or ROUNDS,
        "started_at": started_at,
        "finished_at": _now_iso(),
        "arms": results,
        "model": settings["model"],
        "base_url": settings["base_url"],
        "note": "五臂依次跑，不并行；每个臂一个独立子进程，开关环境隔离。",
    }
    meta_path = os.path.join(out_dir, "long120_all.meta.json")
    _write_meta(meta_path, meta)
    failed = [r for r in results if r["exit_code"] != 0]
    print("[all] 完成：%d 臂；失败 %d 臂；汇总 %s" % (len(results), len(failed), meta_path))
    return 0 if not failed else 4


def main(argv=None):
    ap = argparse.ArgumentParser(description="120 轮五臂长程对比 harness")
    ap.add_argument("--arm", choices=ARMS + ("all",), required=True,
                    help="prompt / fc / default / current / ref / all（all 依次跑五臂）")
    ap.add_argument("--out-dir", default=OUT_DIR, help="输出目录（默认 evals/out）")
    ap.add_argument("--env-file", default=None, help="显式 .env 路径（只读 key，不打印）")
    ap.add_argument("--model", default=None, help="覆盖 LLM_MODEL")
    ap.add_argument("--base-url", default=None, help="覆盖 LLM_BASE_URL")
    ap.add_argument("--temperature", default=None, help="覆盖 LLM_TEMPERATURE")
    ap.add_argument("--max-tokens", default=None, help="覆盖 LLM_MAX_TOKENS")
    ap.add_argument("--timeout", default=None, help="单次请求超时秒数")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 轮（冒烟用，不算正式臂）")
    ap.add_argument("--dry-run", action="store_true", help="不联网，只校验输入与提示词")
    args = ap.parse_args(argv)

    try:
        base = load_base_cases()
        cases_doc = build_cases_120(base)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print("[err] 输入不可用：%s" % exc)
        return 3
    if args.arm in ("prompt", "fc", "all") and not os.path.exists(RULES_PATH):
        # prompt/fc 的 system prompt 需要规则书；引擎臂不读规则书，
        # 故只有 prompt/fc/all 受此闸门约束（all 含 prompt/fc）。
        print("[err] 规则文件不存在：prompts/coc_rules.txt")
        return 3

    dotenv = load_dotenv_values(args.env_file)
    settings = resolve_settings(args, dotenv)
    if args.max_tokens is not None:
        settings["max_tokens"] = int(args.max_tokens)
    if args.timeout is not None:
        settings["timeout"] = int(args.timeout)

    if not settings["api_key"] and not args.dry_run:
        print("[err] 缺少 DEEPSEEK_API_KEY：环境变量与 .env 都没有（key 不会打印）")
        return 2

    print("[cfg] 输入=%d 条；角色=%s；世界=%s"
          % (len(cases_doc["cases"]), cases_doc["character"]["name"],
             cases_doc["world"]["region"]))
    print("[cfg] 模型=%s 接口=%s；key=%s"
          % (settings["model"], settings["base_url"],
             "已读取（不打印）" if settings["api_key"] else "缺失"))

    if args.arm == "all":
        if args.dry_run:
            # 四臂都做纯输入/提示词校验，不联网。
            rc = 0
            for arm in ARMS:
                rc = max(rc, _run_one(arm, cases_doc, settings, args.out_dir, args.limit, True))
            return rc
        return _run_all(args, cases_doc, settings)
    return _run_one(args.arm, cases_doc, settings, args.out_dir, args.limit, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
