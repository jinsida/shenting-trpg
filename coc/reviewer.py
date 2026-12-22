"""
审卡器：创卡期「人物卡 + 背景携带物」一次审
==========================================================
定位：引擎侧程序服务（与 rules_engine 同类，非总线模块）：
  · 审卡在创卡期、会话尚不存在，ModuleContext 挂不上；
  · 审卡需与创卡同请求同步返 JSON（request_ai_output 原语是「下一轮带上」的
    异步形态，不适用）；
  · 审卡零状态读写，物品落卡走 /api/session/new → new_game 既有通道；
  · AI-程序通信墙守卫对象=模块⇄AI 通信，本文件与 rules_engine 同类引擎侧程序服务。

调用链（零旁路）：
  LLM 调用 = self.llm.stream_chat(messages, tools=None) 聚合全文——llm 实例由
  Engine 组装根持有并注入（game_loop.py Engine.__init__），HTTP 出口唯一、
  重试/超时/LLMError 封装/mock 同构全部继承 llm_client 既有实现。

测试词纪律：
  「违禁品」（TUNABLE.reviewer.mock_block_word）只存在于 _mock_review 分支
  （mock_enabled() 为真时本地判定，不发起 LLM 调用）；生产 prompt（_REVIEW_SYSTEM）
  零测试词出现——真实判定走语义（时代 + 人物卡 + 携带物清单逐项判断）。

审卡哲学：
  - 审卡者无否决权：不过项只给具体理由，玩家 [改掉]/[坚持照带]，未处置默认照带；
  - AI 判错允许：prompt 明示理由要具体，玩家可坚持；
  - 失败永不抛出：LLM/解析异常 → 全部照带 + 固定台词（降级不阻塞开局）。
"""
from __future__ import annotations

import json

import config
from engine.llm_client import mock_enabled

# 失败兜底固定台词（审卡者离席，全部照带，不阻塞开局）
_FALLBACK_MESSAGE = "（审卡者翻了个白眼，挥手放行。）"

# 审卡 system prompt（内嵌常量；生产 prompt 零测试词，判定走语义，不依赖关键词）
_REVIEW_SYSTEM = (
    "你是这一次冒险的主持人，负责审视即将出发的调查员。{identity}\n"
    "你的职责：\n"
    "- 看一遍调查员的人物卡（姓名/年龄/性别/背景）与随身携带物清单。\n"
    "- 结合时代背景逐件判断携带物是否合理：不属于这个时代的物件、来历与背景对不上的物件，"
    "指出具体疑点。\n"
    "- 你没有否决权：认为不合适的物品给出具体理由即可，改掉还是坚持照带由玩家自己决定。\n"
    "- AI 也会判错：理由必须具体，让玩家能自己判断你说的对不对；拿不准就放行。\n"
    "- 对人物卡给一句话评价（不奉承、不说教），并对调查员说一句话。\n"
    '只输出 JSON，不要任何多余文字：\n'
    '{{"reviewer": "你的名字", "card_note": "人物卡一句话评价", '
    '"items": [{{"name": "物品名", "ok": true, "reason": "不合适时的具体理由，合适则留空"}}], '
    '"message": "对调查员说的一句话"}}'
)


def _resolve_reviewer(mcp_cfg: dict, module_hint: str = "",
                      kp_name: str = "", kp_desc: str = "") -> dict:
    """审卡者身份判定（纯函数，单测级可断言；身份优先级）。

    ① module_config.host_persona 可选字段（正式化路径，schema 零破坏）
    ② TUNABLE.reviewer.host_keywords 命中 module_hint 或档案 name → 身份素材取档案
    ③ KP 分身透传（kp_name/kp_desc）
    ④ 缺省「KP」
    返回 {name, style, source}。
    """
    cfg = mcp_cfg or {}
    host = cfg.get("host_persona")
    if isinstance(host, dict) and str(host.get("name", "")).strip():
        return {"name": str(host["name"]).strip(),
                "style": str(host.get("style") or host.get("desc") or ""),
                "source": "host_persona"}
    kw = [k for k in (config.TUNABLE.get("reviewer", {}).get("host_keywords") or []) if k]
    mod_name = str(cfg.get("name") or "")
    if kw and any(k in module_hint or k in mod_name for k in kw):
        parts = []
        if mod_name:
            parts.append(mod_name)
        if cfg.get("tone"):
            parts.append(f"基调「{cfg['tone']}」")
        style = "；".join(parts)
        if cfg.get("world_setting"):
            style = (style + "；" if style else "") + str(cfg["world_setting"])[:80]
        return {"name": mod_name or "主持人", "style": style, "source": "host_keywords"}
    if str(kp_name or "").strip():
        return {"name": str(kp_name).strip(), "style": str(kp_desc or ""),
                "source": "kp_persona"}
    return {"name": "KP", "style": "", "source": "default"}


class Reviewer:
    """审卡器：Engine 组装根持有（self.reviewer = Reviewer(self.llm)）。"""

    def __init__(self, llm) -> None:
        self.llm = llm

    # ------------------------------------------------------
    async def review(self, character: dict, items: list, era: str = "",
                     module_hint: str = "", kp_name: str = "",
                     kp_desc: str = "", mcp_cfg: dict | None = None) -> dict:
        """创卡期审卡（无会话、零状态读写）。返回
        {reviewer, card_note, items: [{name, ok, reason}], message}。永不抛出。"""
        identity = _resolve_reviewer(mcp_cfg or {}, module_hint, kp_name, kp_desc)
        clean = []
        for it in (items or []):
            s = str(it).strip()
            if s and s not in clean:
                clean.append(s)
        clean = clean[:20]
        try:
            if mock_enabled():
                return self._mock_review(identity, clean)
            return await self._real_review(identity, character, clean, era)
        except Exception as e:                  # 兜底：审卡失败永不抛出（降级全部照带）
            print(f"[降级] reviewer 审卡异常({type(e).__name__})，全部照带")
            return self._fallback(identity, clean)

    # ------------------------------------------------------
    # mock 分支：本地判定（不发起 LLM 调用）；测试词仅在此消费
    # ------------------------------------------------------
    def _mock_review(self, identity: dict, items: list) -> dict:
        word = config.TUNABLE.get("reviewer", {}).get("mock_block_word", "违禁品")
        out = [{"name": it, "ok": word not in it,
                "reason": "" if word not in it else
                f"这件东西来路不明，{identity['name']}建议你考虑换一件。"}
               for it in items]
        blocked = [it for it in items if word in it]
        message = (f"（{identity['name']}把那件东西拎出来，对着光看了看。）"
                   "这个……带着它上路，恐怕比不带更危险。你可以坚持，但世界会记住的。"
                   if blocked else
                   f"（{identity['name']}扫了一遍你的随身物品，点了点头。）就这些？行，都带上吧。")
        return {"reviewer": identity["name"],
                "card_note": "人物卡看不出大毛病——愿这个名字在接下来的夜里还能被叫起。",
                "items": out, "message": message}

    # ------------------------------------------------------
    # 真实分支：走 engine.llm.stream_chat（零旁路），聚合全文解析 JSON
    # ------------------------------------------------------
    async def _real_review(self, identity: dict, character: dict,
                           items: list, era: str) -> dict:
        sys_prompt = _REVIEW_SYSTEM.format(
            identity=(f"你的身份：{identity['name']}。"
                      + (f"风格与世界观：{identity['style']}。" if identity["style"] else "")))
        age = character.get("age", "?")
        gender = character.get("gender", "未指定")
        bg = str(character.get("bg") or "") or "（未填写）"
        user_prompt = (f"时代：{era or '未指定'}\n"
                       f"人物卡：{character.get('name', '无名者')}，{age} 岁，{gender}。\n"
                       f"背景：{bg}\n"
                       f"随身携带物：{'、'.join(items) if items else '（无）'}\n"
                       "请逐件给出判定（JSON）。")
        messages = [{"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt}]
        async for _ in self.llm.stream_chat(messages, tools=None):
            pass                                    # 聚合全文（产物在 llm.assistant_text）
        text = str(getattr(self.llm, "assistant_text", "") or "")
        return self._parse_review(text, identity, items)

    def _parse_review(self, text: str, identity: dict, items: list) -> dict:
        """截取首个 {...} 块解析 + 字段校验；AI 漏判的物品默认照带（审卡无否决权）。"""
        lo, hi = text.find("{"), text.rfind("}")
        if lo < 0 or hi <= lo:
            raise ValueError("审卡输出无 JSON 块")
        data = json.loads(text[lo:hi + 1])
        raw_items = [r for r in (data.get("items") or []) if isinstance(r, dict)]
        out = []
        for it in items:
            hit = next((r for r in raw_items
                        if str(r.get("name", "")).strip() == it), None)
            out.append({"name": it,
                        "ok": bool(hit.get("ok")) if hit else True,
                        "reason": str(hit.get("reason") or "") if hit else ""})
        return {"reviewer": str(data.get("reviewer") or identity["name"]),
                "card_note": str(data.get("card_note") or ""),
                "items": out,
                "message": str(data.get("message") or "")}

    def _fallback(self, identity: dict, items: list) -> dict:
        return {"reviewer": identity["name"], "card_note": "",
                "items": [{"name": it, "ok": True, "reason": ""} for it in items],
                "message": _FALLBACK_MESSAGE}
