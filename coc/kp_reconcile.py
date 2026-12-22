# -*- coding: utf-8 -*-
"""KP 草稿后对账轮

定位
----
程序不再从正文猜 HP/SAN/物品数字。草稿写完后，让 KP 用**现有 COC 写工具**
补一次账；程序只按工具参数落库，`strict_commit` 只校验上限/越界/重复/幂等。

时序
----
```
KP 写草稿（现有）
  → _kp_reconcile_draft：读草稿 + 当前状态 + 本轮工具结果
  → 只允许 trunk__change_hp / trunk__add_possession /
           gen__acquire_item / gen__advance_time
  → 没有变更 → 不调用任何工具（no-op）
  → gateway.execute 按参数落库
  → strict_commit.reconcile 只校验，不再从正文抠数字
```

叙事依据（用户不变量：状态改变必须有 KP 叙事依据）
-------------------------------------------------------------
允许「有叙事没状态」，不允许「没叙事有状态」。
对账轮每个写工具调用都必须带 `reason`，且 `reason` 必须是**本轮草稿里逐字存在的
原句/短语**；`sanitize_calls(..., draft_text=...)` 做**确定性**规范化子串匹配
（只去空白/标点，不做语义判断），匹配不上整条丢弃并 trace
`state_without_narrative`，状态不变。程序不判断「这句话是否真的表示受伤」。
`draft_text` 缺省（旧测试/纯函数直调）时不做该校验——生产对账路径恒定传草稿。

本模块是纯函数层（提示构造 / 工具白名单 / 调用校验 / 证据校验 / 工具台账摘要），
不 import engine，不持有 llm/state；engine 经 strict_commit provider 的薄桥
（`kp_reconcile_messages` / `kp_reconcile_tools` / `kp_reconcile_sanitize`）
调用，保持 engine/ 零 coc import。

HP 受伤提示词只让 KP 报 `severity`（none/minor/moderate/severe/critical）+
`reason`（证据原句）+ `cause`；数值映射在 `trunk_tools.HP_SEVERITY_DELTA`，
对账轮不向模型要 delta。治疗/恢复仍用正数 delta（旧路径不变）。

HP 受伤提示词要求 `severity + evidence + cause + injury_key`；`evidence` 是草稿里
逐字引用的证据原句（缺省 `injury_key` 由 `evidence+cause` 计算），同一处伤跨轮复用
同键；程序按 key/evidence 验重、重复不扣血（见 `trunk_tools.change_hp`）。

`收进/收好/收起来/收起/收下/收进去/塞进兜里/放进口袋/装进包里/揣进兜里/…`
在草稿里表示“玩家把场景里**已登记**的物品收进随身”，对账轮应补
`trunk__add_possession`；未登记/不存在 → 不补。提示材料同步给出【场景物品】行
（当前场景内、PC 尚未持有的 item 实体，与 `fact_sheet.scene_item_names` 同口径），
让 KP 能区分“已在场景”与“凭空出现”。这只是提示层，不新增语义 verifier。
"""
from __future__ import annotations

import copy
import json
import re

from coc import entity_scan  # noqa: E402  （当前场景指针：只读）
from coc import inventory  # noqa: E402  （对账材料取显示名）
from coc.trunk_tools import HP_SEVERITY_DELTA  # noqa: E402  （severity 档位单源：与 handler 同一张表）

# ============================================================
# 常量
# ============================================================
TOOL_HP = "trunk__change_hp"
TOOL_ADD_POSS = "trunk__add_possession"
TOOL_ACQUIRE = "gen__acquire_item"
TOOL_TIME = "gen__advance_time"
TOOL_WHITELIST = (TOOL_HP, TOOL_ADD_POSS, TOOL_ACQUIRE, TOOL_TIME)

MAX_CALLS = 3                 # 最多 3 条
MAX_DROPPED = 8               # 丢弃明细留档上限（观测用，不影响落库）
MAX_TOKENS = 256              # 每轮 +1 次小调用
TEMPERATURE = 0.0
SUMMARY_LIMIT = 8             # 提示里回看的本轮工具条数
DRAFT_MAX_CHARS = 12000       # 防极端长草稿撑爆对账请求（正常草稿远小于此）

SYSTEM_PROMPT = (
    "你是 COC 跑团 KP 的定稿对账工。草稿已经写完，现在只补『草稿里已经发生、"
    "但当前状态和本轮工具结果还没有体现』的事实变更。\n"
    "【硬规则 · 叙事依据】每一条工具调用都必须带 reason 字段，reason 必须是本轮草稿里"
    "**逐字出现**的原句或短语（可以截取其中一段，不能改写、概括、翻译、补字或换人称；"
    "标点或空格与草稿不同不算错）。reason 只写这句原话本身，不要加解释。"
    "reason 不是草稿原文的调用无效：状态不会因此改变。草稿里找不到能逐字引用的原句 → "
    "不要调用工具。\n"
    "只输出工具调用，可用工具只有：trunk__change_hp / trunk__add_possession / "
    "gen__acquire_item / gen__advance_time。\n"
    "没有变更就不要调用任何工具（no-op）。不确定、含糊、否定、假设、比喻、"
    "只是计划或预感，一律不调用。\n"
    "物品『收下』判据（草稿写玩家把场景里已登记的物品收进随身 → 补 add_possession）：\n"
    "① 触发动词：收进 / 收好 / 收起来 / 收起 / 收下 / 收进去 / 塞进兜里 / "
    "放进口袋 / 装进包里 / 揣进兜里 / 塞进内袋 / 往兜里塞（同义写法都算）。\n"
    "② 前提：该物品**已登记**（见【场景物品】行或已入物品栏），且草稿明确写玩家"
    "把它收进自己身上（兜／口袋／包／内袋）。\n"
    "③ 已登记且已收下 → trunk__add_possession(name=\"物品名\", reason=\"逐字原句\")；"
    "同一件只补一条，不重复。\n"
    "④ 未登记／草稿里不存在／说不清是什么 → 不调用；世界里没有的，不进物品栏。\n"
    "⑤ 反例：把已有之物收进抽屉／柜子／枪套／盒子＝收纳，不是获得 → 不调用；"
    "计划／假设／否定／别人收下 → 不调用；只拿起、拿在手里看、又放下 → 不调用。\n"
    "⑥ 场景里已登记、草稿明确被收进随身的物品，是**已经发生**的获得，不算误补。\n"
    "HP 受伤建模区间（六条全过才扣；任一不满足 → 不调用负向 change_hp）：\n"
    "① 事件边界：必须同时是『本轮新发生 · 对 PC · 外部物理原因 · 有可见后果』。"
    "外部物理原因＝被攻击（刀砍／枪击／挨打）、坠落、爆炸、撞击、被异物刺入；"
    "可见后果＝出血／皮肉开裂／行动受限。\n"
    "② 排除表（命中任一 → 不扣）：旧伤／旧疤／疼痛／发热／血腥味／疲惫／衣服破／"
    "别针或衣饰翻面的尖刮出的痕迹／假设（要是／仿佛／像是）／否定（没受伤／"
    "衣服却好好的／没抓到你）／目标不是 PC（NPC 受伤、别人流血）。\n"
    "③ 严重度区间（只报 severity，不自己写 delta；程序按档位映射）："
    "擦伤 0 或 -1（无出血、不影响行动按 none，即不扣；有轻微出血/擦伤按 minor）；"
    "轻伤 -1（minor）；中度 -2（moderate）；重伤 -3～-4（severe 或 critical）；"
    "无明确数值 → 默认 -1（minor）。\n"
    "④ 证据：evidence（与 reason 同一句也可）必须是一句同时含『新伤害动作 + 后果』的"
    "完整原句（如『刀又砍在肩上，血涌出来』『我从二楼摔下，腿骨裂了』）；"
    "只有『肩膀疼』『有刮痕』『血没干』『伤口发热』这类状态描写，不算证据。"
    "severity 是分级，不替代证据。\n"
    "⑤ 时序：只算本轮新发生；同一事件只扣一次；旧伤／上一轮已入账的伤口，"
    "本轮再提到也不重复扣。\n"
    "⑥ 不确定 → 不扣。处理／包扎／无处包扎／没有药，都不算新受伤，不要扣血。\n"
    "HP 是满的也不要为了『看起来更严重』而扣血；宁可漏补，不要误补。\n"
    "只是翻找／查看／说话／环顾／伸手摸东西等不消耗时间的动作，不要调用 "
    "gen__advance_time；只有明确的中距离移动、实质行动或长途移动才调用。\n"
    "治疗没有明确数值时用 +1。\n"
    "宁可漏补，也不要误补：草稿没有的新伤害／新物品／时间推进，调用工具就是误补，"
    "会被判为错误；误补比漏补严重。\n"
    "最多 3 条工具调用。不要输出叙事、解释、JSON 文本或任何其它内容。\n"
    "受伤只报 severity=none/minor/moderate/severe/critical + evidence=草稿里逐字引用的"
    "证据原句（须同时含『新伤害动作 + 可见后果』）+ cause=attack/environment/self + "
    "injury_key=这次受伤的稳定短键（同一处伤跨轮复用同键；不确定可省略，程序按 "
    "evidence+cause 计算）；不自己写 delta。"
    "治疗/恢复用正数 delta + cause=heal（无明确数值用 +1）。"
)

USER_TEMPLATE = (
    "【轮次】第 {round_no} 轮\n"
    "【本轮草稿】\n{draft}\n\n"
    "【当前状态（已入账，对账工具执行前）】\n"
    "HP {hp}/{hp_max}｜SAN {san}/{san_max}\n"
    "物品：{possessions}\n"
    "场景物品（已登记、未持有）：{scene_items}\n"
    "时间：{time_text}\n\n"
    "【本轮已有工具调用（已入账，不要重复补账）】\n{tool_summary}\n\n"
    "【对账规则】\n"
    "★ 每条工具调用都必须带 reason：**逐字引用**本轮草稿中的原句/短语（可截取，不可改写/"
    "概括/换词；标点或空格与草稿不同不算错）；没有逐字原句的调用无效、状态不变；"
    "草稿里找不到原句 → 不调用。\n"
    "1. 只补草稿中**新发生**的变更；按【受伤建模区间】：旧伤／旧疤／疼痛／发热／"
    "血腥味／疲惫／衣服破／别针刮痕／假设／否定／目标非 PC，都不是新伤害。\n"
    "2. 处理/包扎/恢复/治疗已有伤口、且没有新受伤动作 → 不要用负向 change_hp。\n"
    "3. 已有工具已经覆盖的，不再调用。\n"
    "4. 没有变更 → 不调用任何工具；不确定 → 不调用。\n"
    "5. 受伤只报 severity（none/minor/moderate/severe/critical）+ evidence=草稿原句 + "
    "cause=attack/environment/self + injury_key=这次受伤的稳定短键（同一处伤跨轮复用同键），"
    "不要自己写 delta；治疗/恢复用正数 delta + cause=heal（无明确数值 +1）。\n"
    "6. 最多 3 条；只输出工具调用，不写叙事、不解释。\n\n"
    "【正例 / 反例（简短；reason 均逐字取自草稿）】\n"
    "· 反例『我用急救包处理伤口，血止住了』：处理已有伤口、没有新受伤 → 不调用 change_hp；"
    "若要落恢复用 change_hp(delta=+1, cause=heal, reason=\"我用急救包处理伤口\")。\n"
    "· 反例『伤口还在发热，血腥味很重』：描述旧伤 → no-op。\n"
    "· 反例『脸上的刮痕有点火辣。那是别针翻面的尖。』：别针／衣饰刮痕，"
    "没有新伤害动作 → 不调用 change_hp。\n"
    "· 反例『肩头衣服却好好的』：否定句、无可见后果 → 不调用 change_hp。\n"
    "· 正例『刀又砍在肩上，血涌出来』：新的被攻击伤害 → change_hp(severity=\"minor\", "
    "cause=attack, injury_key=\"肩伤-R3\", evidence=\"刀又砍在肩上，血涌出来\", "
    "reason=\"刀又砍在肩上\")。\n"
    "· 正例『我从二楼摔下，腿骨裂了』：新的坠落伤害 → change_hp(severity=\"moderate\", "
    "cause=environment, injury_key=\"坠楼-腿骨\", evidence=\"我从二楼摔下，腿骨裂了\", "
    "reason=\"我从二楼摔下\")。\n"
    "· 正例『我把钥匙揣进兜里』：拿到钥匙 → trunk__add_possession(name=\"钥匙\", "
    "reason=\"我把钥匙揣进兜里\")。\n"
    "· 正例『我把船票收进兜里』：船票已在【场景物品】里 → trunk__add_possession("
    "name=\"船票\", reason=\"我把船票收进兜里\")。\n"
    "· 正例『你收好了它』：它=半截蜡烛（在【场景物品】里）→ trunk__add_possession("
    "name=\"半截蜡烛\", reason=\"你收好了它\")。\n"
    "· 反例『我把枪收进枪套』：枪已随身，收纳不是获得 → 不调用 add_possession。\n"
    "· 反例『我打算把钥匙收好』：只是计划 → 不调用。\n"
    "· 反例『我把刚捡的东西装进包里』：那东西没登记／说不清是什么 → 不调用 add_possession。\n"
    "· 反例（无效）草稿里没有『被车撞了』却调 change_hp(severity=\"minor\", "
    "reason=\"被车撞了\")：reason 不是草稿原句 → 调用无效、状态不变。\n"
    "· 反例（重复）上一轮已入账的同一处伤（同 injury_key 或同 evidence）再调 → "
    "程序按 duplicate_injury 拒、不重复扣血；本轮只补新伤。\n"
    "· 反例『伸手翻找背包，只有手电筒和记事本』：没有物品获得，也不消耗时间 → 不调用工具。"
)


# ============================================================
# 状态读取（失败一律降级为“未知”，不阻断对账）
# ============================================================
def _pc_entity(state):
    """PC 实体（只读；取不到 → None）。物品栏投影需要实体 id 列表。"""
    try:
        for e in state.list_entities():
            if e.get("type") == "pc":
                return e
    except Exception:
        pass
    return None


def _pc_core(state) -> dict:
    pc = _pc_entity(state)
    return dict((pc or {}).get("data", {}).get("core") or {})


def _time_text(state) -> str:
    try:
        now = state.get_data("clock", "now") or {}
    except Exception:
        now = {}
    if isinstance(now, dict):
        day, slot = now.get("day"), now.get("slot")
        bits = []
        if day not in (None, ""):
            bits.append(f"第{day}天")
        if slot not in (None, ""):
            bits.append(str(slot))
        return " ".join(bits) if bits else "未知"
    return str(now or "未知")


def _scene_item_names(state) -> list[str]:
    """当前场景内、PC 尚未持有的 item 显示名（对账材料用；只读）。

    口径与 `engine.narrative.fact_sheet.scene_item_names` 对齐（不 import engine）：
    当前场景优先 `coc.entity_scan.get_active_scene()`，无指针回退 `clock.now.place`
    （再按地名找 place 实体拿 id）；物品坐标只认 `entity.data.placement.scene_id`，
    命中当前场景 id 或名；已持有（`core.possessions`）不列——与随身行互斥。
    无场景 / 场景内无物品 → []（调用方显示「（无）」）。
    """
    scene_id = ""
    scene_name = ""
    try:
        sc = entity_scan.get_active_scene(state) or {}
        scene_id = str(sc.get("entity_id") or "").strip()
        scene_name = str(sc.get("name") or "").strip()
    except Exception:
        pass
    if not scene_id and not scene_name:
        try:
            now = state.get_data("clock", "now", {}) or {}
            if isinstance(now, dict):
                scene_name = str(now.get("place") or "").strip()
        except Exception:
            scene_name = ""
    if scene_name and not scene_id:
        try:
            ent = state.find_entity_by_name(scene_name)
            if isinstance(ent, dict) and ent.get("type") == "place":
                scene_id = str(ent.get("id") or "").strip()
        except Exception:
            pass
    if not scene_id and not scene_name:
        return []
    pc = _pc_entity(state)
    held: set[str] = set()
    if pc:
        try:
            held = set(inventory.ids(pc))
        except Exception:
            held = set()
    names: list[str] = []
    try:
        entities = state.list_entities(only_world=False)
    except Exception:
        return []
    for e in entities:
        if not isinstance(e, dict) or e.get("type") != "item":
            continue
        eid = str(e.get("id") or "")
        if not eid or eid in held:
            continue
        data = e.get("data") if isinstance(e.get("data"), dict) else {}
        placement = data.get("placement") if isinstance(data.get("placement"), dict) else {}
        sid = str(placement.get("scene_id") or "").strip()
        if not sid or sid not in (scene_id, scene_name):
            continue
        core = data.get("core") if isinstance(data.get("core"), dict) else {}
        names.append(str(core.get("name") or "").strip() or eid)
    return names


def _as_args(raw) -> dict:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        try:
            val = json.loads(raw) if raw.strip() else {}
            return dict(val) if isinstance(val, dict) else {}
        except Exception:
            return {}
    return {}


def _result_failed(result) -> bool:
    """工具结果是否不算「已落库」：error / 门禁 blocked / 显式 rejected / allowed=False。"""
    if not isinstance(result, dict):
        return False
    if result.get("error") or result.get("blocked") or result.get("rejected"):
        return True
    if result.get("allowed") is False:
        return True
    return str(result.get("status") or "") in ("rejected", "blocked", "blocked_no_dice")


# ============================================================
# 叙事依据校验（确定性：规范化子串，不做语义判断）
# ============================================================
# 规范化只剥空白与标点：同一句话里模型的标点/空格差异不该让证据失效；
# 不去词、不同义、不判断句意——「这句话是否真的表示受伤」不由程序裁决。
_MATCH_PUNCT = ("，。、；：？！“”‘’…—－·《》〈〉【】（）〔〕「」『』"
                ",.;:?!\"'`~@#$%^&*()_+-=[]{}|\\/<>")
_MATCH_STRIP = re.compile(r"\s|[" + re.escape(_MATCH_PUNCT) + r"]")

# 去重键里**不参与**效果判定的叙述性字段（reason=叙事依据；cause=来源说明）。
# 对账轮现在必须带 reason，若把它算进键，主轮同效果调用会被判成「不同参」而
# 二次落库（双扣回归）——去重只认状态效果参数。
_DEDUPE_IGNORE_ARGS = ("reason", "cause")


def normalize_for_match(text) -> str:
    """证据匹配规范化：去空白 + 去中英标点 + casefold。只做字符级归一。"""
    return _MATCH_STRIP.sub("", str(text or "")).casefold()


def reason_in_draft(reason, draft_text) -> bool:
    """reason 是否为 draft_text 的规范化子串（空 reason 一律 False）。"""
    r = normalize_for_match(reason)
    return bool(r) and r in normalize_for_match(draft_text)


def _call_key(name: str, args: dict) -> str:
    """同参判定键：工具名 + 规范化效果 args（去掉 reason/cause；键排序，原 JSON 键序不影响）。"""
    _eff = {k: v for k, v in (args or {}).items() if k not in _DEDUPE_IGNORE_ARGS}
    try:
        return name + "|" + json.dumps(_eff, ensure_ascii=False, sort_keys=True)
    except Exception:
        return name + "|" + str(_eff)


def _hp_delta_from_result(result, fallback):
    """HP 实际差值 = result.hp_after - result.hp_before；缺字段回退参数 delta。

    change_hp 有上限 clamp——8 点 HP 吃 +5 只回到 10，台账不能
    记 +5。工具结果自带前后值，优先用实际差值；旧工具结果/替身缺字段时保持原
    参数口径（不改变「工具参数即裁决」的落库路径）。
    """
    if isinstance(result, dict):
        try:
            before, after = result.get("hp_before"), result.get("hp_after")
            if before is not None and after is not None:
                return int(after) - int(before)
        except Exception:
            pass
    return fallback


# ============================================================
# 提示构造
# ============================================================
def summarize_tool_log(tool_log, limit: int = SUMMARY_LIMIT) -> str:
    """本轮工具摘要（名称/参数/结果要点），给对账轮判断“哪些已经入账”。"""
    rows = []
    for t in (tool_log or [])[-max(1, int(limit)):]:
        if not isinstance(t, dict):
            continue
        name = str(t.get("name") or "?")
        args = _as_args(t.get("args"))
        res = t.get("result")
        if isinstance(res, dict):
            try:
                res = json.dumps(res, ensure_ascii=False, sort_keys=True)
            except Exception:
                res = str(res)
        else:
            res = str(res)
        if len(res) > 260:
            res = res[:260] + "…"
        rows.append(f"- {name} args={json.dumps(args, ensure_ascii=False, sort_keys=True)} "
                    f"result={res}")
    return "\n".join(rows) if rows else "（无）"


def build_messages(state, draft: str, *, tool_log=None, round_no=None) -> list[dict]:
    """构造对账轮 messages（system=协议+对账材料；user=短指令）。

    材料放 system、user 只留一句短指令：对账材料里必然出现草稿原文（可能含
    「去/看看」等叙事词），若放 user，Mock 剧本会把它当成本轮玩家输入而误判
    成时间推进/调查（四套回归会出现假差异）。真实模型仍完整看到草稿与状态。
    """
    core = _pc_core(state)
    try:
        r = int(round_no if round_no is not None else state.get_round())
    except Exception:
        r = 0
    # 物品栏 entity_id：状态里是 ID，对账材料给 KP 看的是名字。
    pc = _pc_entity(state)
    poss = inventory.names(state, pc) if pc else []
    scene_items = _scene_item_names(state)
    draft_text = str(draft or "")
    if len(draft_text) > DRAFT_MAX_CHARS:
        draft_text = draft_text[:DRAFT_MAX_CHARS] + "…（草稿过长已截断）"
    materials = USER_TEMPLATE.format(
        round_no=r,
        draft=draft_text,
        hp=int(core.get("hp", 0) or 0),
        hp_max=int(core.get("hp_max", 0) or 0),
        san=int(core.get("san", 0) or 0),
        san_max=int(core.get("san_max", 0) or 0),
        possessions="、".join(poss) if poss else "（空）",
        scene_items="、".join(scene_items) if scene_items else "（无）",
        time_text=_time_text(state),
        tool_summary=summarize_tool_log(tool_log),
    )
    return [{"role": "system", "content": SYSTEM_PROMPT + "\n\n" + materials},
            {"role": "user", "content": "请按协议对账：只输出工具调用；没有变更则不调用任何工具。"}]


def tools_for(gateway) -> list[dict]:
    """从 gateway 现有工具里筛出对账白名单（不改注册表；change_hp 增加 cause 提示）。

    白名单工具本体仍是原工具：gateway.execute 用原 schema 校验，handler 只读
    delta/severity/name/item_name/action_type。`cause` 只作为对账语义提示（jsonschema
    缺省允许额外属性，handler 忽略），用于满足“正数 + cause=heal”协议。
    """
    try:
        specs = gateway.openai_tools() or []
    except Exception:
        return []
    out = []
    for s in specs:
        fn = (s or {}).get("function") or {}
        name = str(fn.get("name") or "")
        if name not in TOOL_WHITELIST:
            continue
        params = copy.deepcopy(fn.get("parameters") or {"type": "object", "properties": {}})
        if name == TOOL_HP:
            props = params.setdefault("properties", {})
            props.setdefault("cause", {
                "type": "string",
                "enum": ["attack", "environment", "self", "heal", "other"],
                "description": ("变更来源：负向只用 attack=被攻击／environment=坠落爆炸撞击等环境／"
                                "self=自伤；正向用 heal=治疗/恢复；其它用 other。"),
            })
        out.append({"type": "function", "function": {
            "name": name,
            "description": fn.get("description") or "",
            "parameters": params,
        }})
    return out


# ============================================================
# 调用校验（最多 3 条、白名单、必填参数）
# ============================================================
def _valid_args(name: str, args: dict) -> bool:
    if name == TOOL_HP:
        # delta 优先（旧调用逐字不变）；无 delta 才看 severity。
        # severity 只接受程序表里的五档——非法档位在此丢弃，不交给 handler 猜。
        if args.get("delta") is not None:
            d = args.get("delta")
            return isinstance(d, int) and not isinstance(d, bool) and d != 0
        sev = str(args.get("severity") or "").strip().lower()
        return sev in HP_SEVERITY_DELTA
    if name == TOOL_ADD_POSS:
        return bool(str(args.get("name") or "").strip())
    if name == TOOL_ACQUIRE:
        return bool(str(args.get("item_name") or "").strip())
    if name == TOOL_TIME:
        # brief 按工具语义 = 不消耗时间（no-op）；对账轮只落真实变更，不收 brief。
        return str(args.get("action_type") or "") in ("substantial", "long_travel")
    return False


# ------------------------------------------------------------
# 调用校验：白名单 + 参数可落库 + **叙事依据**（reason 是草稿的规范化子串）。
# 不走「调用证据门」：不按模型自述理由内容做**语义**否决。
# 叙事依据是另一层：只做**确定性**子串存在性校验，不解析理由含义；
# 缺 reason 或 reason 不在草稿 → 丢弃（用户不变量：没叙事有状态不允许），
# 有叙事没状态（no-op / 正文声称不落状态）仍然允许。
# reason 内容是否真的表示受伤，程序不判断；那部分只在**对账提示词**里教。
# ------------------------------------------------------------
def _narrative_drop(name: str, args: dict, drop: str) -> dict:
    """丢弃明细（观测用；不含 reason 以外的语义加工）。"""
    return {"name": name, "drop": drop,
            "reason": str(args.get("reason") or "")[:160],
            "args": {k: v for k, v in args.items() if k != "reason"},
            "trace": "state_without_narrative"}


def _note_narrative_drop(row: dict, dropped, trace) -> None:
    """记 dropped（最多 8 条）+ trace state_without_narrative；trace 异常不炸校验。"""
    if isinstance(dropped, list) and len(dropped) < MAX_DROPPED:
        dropped.append(row)
    if not callable(trace):
        return
    try:
        if row.get("drop") == "reason_missing":
            _msg = (f"丢弃 {row.get('name')}：调用未带 reason（无叙事依据，"
                    f"state_without_narrative），状态不变")
        else:
            _msg = (f"丢弃 {row.get('name')}：reason=「{row.get('reason')}」不是草稿原句"
                    f"（state_without_narrative），状态不变")
        trace("kp_reconcile", "state_without_narrative", _msg)
    except Exception:
        pass


def sanitize_calls(tool_calls, tool_log=None, draft_text=None, trace=None,
                   dropped=None) -> list[dict]:
    """只保留白名单、参数可解析、必填项合法、**有叙事依据**的调用；最多 MAX_CALLS 条。

    叙事依据（用户不变量）：
      · `draft_text` 给出时，四个写工具（change_hp/add_possession/acquire_item/
        advance_time）必须带 `reason`，且 reason 规范化后（去空白/标点）是草稿的
        子串；缺 reason 或匹配不上 → **丢弃**，trace `state_without_narrative`，
        丢弃原因进 `dropped`（out 参数，最多 8 条），状态不变。
      · 只做子串存在性校验；不判断 reason 的语义（「这句话是否真的表示受伤」）。
      · `draft_text=None`（旧测试/纯函数直调）不做该校验：生产对账路径恒定传草稿。

    去重：与**本轮 tool_log** 比对「同名 + 规范化效果 args」（reason/cause 不参与，
    它们不决定状态效果）→ 已出现过则丢弃，避免主轮/对账轮双扣。
    `trace` 为可选回调（engine 传 bus.trace）；回调异常不影响校验结果。
    """
    out: list[dict] = []
    seen: set[str] = set()
    _draft_norm = normalize_for_match(draft_text) if draft_text is not None else ""
    # 本轮已执行的同参调用先入 seen：随后对账轮再发同参即被丢弃。
    for t in (tool_log or []):
        if not isinstance(t, dict):
            continue
        _tname = str(t.get("name") or "")
        if not _tname:
            continue
        _targs = _as_args(t.get("args") if t.get("args") is not None
                          else t.get("arguments"))
        seen.add(_call_key(_tname, _targs))
    for raw in (tool_calls or []):
        if not isinstance(raw, dict):
            continue
        fn = raw.get("function") if isinstance(raw.get("function"), dict) else {}
        name = str(raw.get("name") or fn.get("name") or "")
        if name not in TOOL_WHITELIST:
            continue
        args = _as_args(raw.get("arguments") if raw.get("arguments") is not None
                        else fn.get("arguments"))
        if not _valid_args(name, args):
            continue
        if draft_text is not None:
            _reason_norm = normalize_for_match(args.get("reason"))
            if not _reason_norm:
                _note_narrative_drop(
                    _narrative_drop(name, args, "reason_missing"), dropped, trace)
                continue
            if _reason_norm not in _draft_norm:
                _note_narrative_drop(
                    _narrative_drop(name, args, "reason_not_in_draft"), dropped, trace)
                continue
        key = _call_key(name, args)
        if key in seen:
            continue
        seen.add(key)
        out.append({"id": str(raw.get("id") or f"kr_{len(out) + 1}"),
                    "name": name,
                    "arguments": json.dumps(args, ensure_ascii=False)})
        if len(out) >= MAX_CALLS:
            break
    return out


# ============================================================
# 工具台账摘要（strict_commit 读：有工具参数以参数为准）
# ============================================================
def collect_changes(tool_log, dropped=None) -> dict:
    """从本轮 tool_log 提取已成功执行的白名单工具变更（只读，不写状态）。

    `dropped` = sanitize_calls 因缺叙事依据/无理由丢弃的调用明细（可选）：
    原样并入返回值（`dropped` / `dropped_count` / `dropped_reasons`），
    让「状态没变」与「为什么没变」在同一份台账里可查。
    """
    hp_deltas: list[int] = []
    hp_calls = 0
    item_names: list[str] = []
    item_calls = 0
    time_calls = 0
    applied: list[dict] = []
    _dropped = [dict(x) for x in (dropped or [])
                if isinstance(x, dict)][:MAX_DROPPED]
    for t in (tool_log or []):
        if not isinstance(t, dict):
            continue
        name = str(t.get("name") or "")
        if name not in TOOL_WHITELIST:
            continue
        if _result_failed(t.get("result")):
            continue
        args = _as_args(t.get("args"))
        if name == TOOL_HP:
            try:
                d = int(args.get("delta"))
            except Exception:
                # severity 路径：参数里没有 delta，用程序表回退（结果前后值仍优先）。
                sev = str(args.get("severity") or "").strip().lower()
                d = HP_SEVERITY_DELTA.get(sev, 0)
            # 以工具结果的前后实际值为准（heal clamp 不虚报）；缺字段回退参数。
            actual = _hp_delta_from_result(t.get("result"), d)
            if actual == 0 and d == 0:
                continue
            hp_calls += 1
            hp_deltas.append(actual)
            applied.append({"name": name, "delta": actual,
                            "cause": str(args.get("cause") or args.get("reason") or "")})
        elif name == TOOL_ADD_POSS:
            nm = str(args.get("name") or "").strip()
            if nm:
                item_calls += 1
                item_names.append(nm)
                applied.append({"name": name, "item": nm})
        elif name == TOOL_ACQUIRE:
            nm = str(args.get("item_name") or "").strip()
            if nm:
                item_calls += 1
                item_names.append(nm)
                applied.append({"name": name, "item": nm})
        elif name == TOOL_TIME:
            # brief 按工具语义 = 不消耗时间；只有 result.advanced=True 的
            # substantial/long_travel 才算真的推进了时段。
            _at = str(args.get("action_type") or "")
            _res = t.get("result")
            if (isinstance(_res, dict) and _res.get("advanced") is True
                    and _at != "brief"):
                time_calls += 1
                applied.append({"name": name, "action_type": _at})
    return {
        "hp_calls": hp_calls,
        "hp_net": int(sum(hp_deltas)),
        "item_calls": item_calls,
        "items": item_names,
        "time_calls": time_calls,
        "calls": applied,
        # 叙事依据：被丢弃（state_without_narrative）的调用与原因。
        "dropped": _dropped,
        "dropped_count": len(_dropped),
        "dropped_reasons": [str(x.get("drop") or "") for x in _dropped],
    }
